"""A search the Lumen Server holds back until the person's permission, as every surface that shows a waiting request draws it:
the words of the web card (web/src/tool-approval.tsx), the query as it would leave and who receives it, and a click that
sends nothing but her answer. The rows are the ones the server lists for a paired desktop (tool_approval::pending)."""
import os
from pathlib import Path
import re
import tempfile
import time
import unittest
from unittest.mock import patch
from uuid import uuid4

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')

import test_search_qml as search_tests

EXPLAINS = ('Lumen hat hier Privates von dir und fremde Inhalte gelesen. Diese Suche geht erst mit deiner Erlaubnis hinaus: '
            'genau so, genau einmal.')
EXPLAINS_EN = ('Lumen has read something of yours and content from outside here. This search only goes out with your '
               'permission: exactly like this, exactly once.')
# Backslashes, quotes and two spaces in a row: what leaves is shown, not an escaped or JSON form of it.
QUERY = 'Fehler "E24"  in C:\\Programme\\Gerät ' + 'sehrlangeswort' * 30 + ' SCHLUSS'


def held(title='Websuche', query=QUERY, recipient='Exa (mcp.exa.ai)', country=None):
    return dict(kind='tool', id=str(uuid4()), title=title, body=query, operation='search', device=None,
                device_name=recipient, owner_name=None, revision=None, country=country,
                origin=(recipient or '') + (', Land ' + country if country else ''))


def computer(command='cd /tmp\nrm -rf alt', name='Werkstatt'):
    return dict(kind='tool', id=str(uuid4()), title='Befehl auf „' + name + '“ ausführen.', body=command,
                device=str(uuid4()), device_name=name)


def places():
    return held('Ortssuche für das Wetter', 'Winterthur', 'Open-Meteo (geocoding-api.open-meteo.com)', 'CH')


class CardTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from PySide6.QtWidgets import QApplication
        cls.app = QApplication.instance() or QApplication([])

    def backend(self):
        from PySide6.QtCore import QSettings
        from desktop_backend import DesktopBackend
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        backend = DesktopBackend(tmp.name)
        backend.settings = QSettings(tmp.name + '/state.ini', QSettings.IniFormat)
        backend.execution = 'server'
        self.addCleanup(backend.shutdown)
        return backend

    def listed(self, backend, *rows):
        shown = []
        backend.requestsChanged.connect(lambda permissions, questions: shown.append(permissions))
        backend._apply_response((backend.generation, 'approvals', list(rows), False))
        return shown[-1]

    def test_the_card_says_what_the_web_card_says_in_german_and_english(self):
        import lumen_i18n
        words = dict(de=('Websuche', 'Ortssuche für das Wetter', EXPLAINS, 'Suchfrage', 'Land', 'Geht an'),
                     en=('Web search', 'Weather place search', EXPLAINS_EN, 'Search query', 'Country', 'Sent to'))
        for language, (web, weather, explains, query, country, recipient) in words.items():
            with self.subTest(language), patch.object(lumen_i18n, 'language', return_value=language):
                first, second = self.listed(self.backend(), held(), places())
                self.assertEqual(first['heading'], web)
                self.assertEqual(first['patterns'], [explains, query, QUERY, recipient, 'Exa (mcp.exa.ai)'])
                self.assertEqual(first['meta'], [1, 3])
                self.assertEqual(second['heading'], weather)
                self.assertEqual(second['patterns'], [explains, query, 'Winterthur', country, 'CH', recipient,
                                                      'Open-Meteo (geocoding-api.open-meteo.com)'])
                self.assertEqual(second['meta'], [1, 3, 5])
                for card in (first, second):
                    self.assertFalse(card['incomplete'])
                    self.assertTrue(card['id'].startswith('tool:'))
                    self.assertEqual(card['id'].count(':'), 1)  # no fingerprint: the answer carries the yes or no alone

    def test_nothing_in_a_query_goes_unseen_and_a_card_without_one_cannot_be_allowed(self):
        odd = 'a' + chr(0x202e) + chr(0x200b) + chr(0xfffc) + '\nb'
        card, = self.listed(self.backend(), held(query=odd))
        mark = lambda code: chr(92) + 'u{' + format(code, 'X') + '}'
        self.assertEqual(card['patterns'][2], 'a' + mark(0x202e) + mark(0x200b) + mark(0xfffc) + mark(0x0a) + '\nb')
        for row in (held(query=''), held(recipient=None)):
            card, = self.listed(self.backend(), row)
            self.assertTrue(card['incomplete'])

    def test_the_line_beside_a_waiting_request_says_it_waits_for_permission(self):
        import lumen_i18n
        for language, words in (('de', 'Server · Wartet auf Erlaubnis'), ('en', 'Server · Waiting for permission')):
            with self.subTest(language), patch.object(lumen_i18n, 'language', return_value=language):
                backend, said = self.backend(), []
                backend.statusChanged.connect(said.append)
                with patch.object(backend, '_run'):
                    backend._apply_response((backend.generation, 'poll', (dict(id=str(uuid4()), state='waiting_approval'), []), False))
                self.assertEqual(said[-1], words)
        self.assertNotIn('Server · Freigabe im Server erforderlich', lumen_i18n.catalog())

    def test_a_command_on_her_computer_is_allowed_for_the_task_in_the_words_of_the_web_card(self):
        import lumen_i18n
        from assistant import ChatPanel
        from PySide6.QtCore import QSettings
        from PySide6.QtWidgets import QPushButton
        words = dict(
            de=('Befehl auf deinem Rechner erlauben?', 'Rechner', 'Befehl', 'Niemand schaut zu, und Lumen hat Fremdes '
                'gelesen. Deine Erlaubnis gilt für alle weiteren Befehle und Dateiübertragungen dieses Auftrags, '
                'auch auf anderen deiner Rechner.',
                'Für diesen Auftrag erlauben'),
            en=('Allow a command on your computer?', 'Computer', 'Command', 'Nobody is watching, and Lumen has read '
                'foreign content. Your permission covers every further command and file transfer of this task, '
                'on your other computers too.',
                'Allow for this task'))
        for language, (heading, device, command, explains, allow) in words.items():
            with self.subTest(language), patch.object(lumen_i18n, 'language', return_value=language):
                card, empty = self.listed(self.backend(), computer(), computer(command=''))
                self.assertEqual((card['heading'], card['allow']), (heading, allow))
                self.assertEqual(card['patterns'], [device, 'Werkstatt', command, 'cd /tmp\nrm -rf alt', explains])
                self.assertEqual((card['incomplete'], empty['incomplete']), (False, True))
        with tempfile.TemporaryDirectory() as tmp:
            panel = ChatPanel(tmp, settings=QSettings(tmp + '/assistant.ini', QSettings.IniFormat))
            try:
                card, = self.listed(self.backend(), computer())
                panel.show_requests([card], [])
                self.assertEqual([b.text() for b in panel.requests.widget().findChildren(QPushButton)],
                                 ['Ablehnen', 'Für diesen Auftrag erlauben'])
            finally:
                panel.backend.shutdown()
                panel.close()

    def test_only_the_message_is_allowed_once_but_a_file_transfer_is_allowed_for_the_task(self):
        import lumen_i18n
        message = dict(kind='tool', id=str(uuid4()), tool='lumen_chat_write', chat=str(uuid4()),
                       device_name='Team', body='Hallo\nWelt')
        transfer = dict(computer('Bericht.pdf'), tool='lumen_files_transfer')
        for lang, heading, once, file_heading, label, task in (
                ('de', 'Nachricht in „Team“ senden?', 'Einmal erlauben',
                 'Dateiübertragung auf deinem Rechner erlauben?', 'Datei', 'Für diesen Auftrag erlauben'),
                ('en', 'Send this message to “Team”?', 'Allow once',
                 'Allow a file transfer on your computer?', 'File', 'Allow for this task')):
            with self.subTest(lang=lang), patch.object(lumen_i18n, 'language', return_value=lang):
                chat, file, empty = self.listed(self.backend(), message, transfer, dict(message, body=''))
                self.assertEqual((chat['heading'], chat['allow']), (heading, once))
                self.assertEqual(chat['patterns'][chat['field']], message['body'])
                self.assertFalse(chat['incomplete'])
                self.assertIn('Erlaubnis' if lang == 'de' else 'permission', chat['patterns'][-1])
                self.assertTrue(empty['incomplete'])
                self.assertEqual((file['heading'], file['allow']), (file_heading, task))
                self.assertEqual(file['patterns'][2:4], [label, transfer['body']])

    def test_file_transfer_buttons_fit_in_a_narrow_files_panel(self):
        from PySide6.QtCore import QSettings
        from PySide6.QtTest import QTest
        from PySide6.QtWidgets import QVBoxLayout, QWidget
        from assistant import ChatPanel
        with tempfile.TemporaryDirectory() as tmp, patch('desktop_backend.DesktopBackend.refresh_sessions'):
            host = QWidget()
            host.setStyleSheet(Path(__file__).with_name('files.qss').read_text())
            panel = ChatPanel(tmp, parent=host, settings=QSettings(tmp + '/panel.ini', QSettings.IniFormat))
            QVBoxLayout(host).addWidget(panel)
            try:
                host.resize(470, 730)
                host.show()
                spacing = panel.layout().spacing()
                card, = self.listed(self.backend(), dict(computer('Bericht.pdf'), tool='lumen_files_transfer'))
                panel.show_requests([card], [])
                QTest.qWait(100)
                self.assertEqual(panel.requests.verticalScrollBar().maximum(), 0)
                self.assertEqual(panel.requests.horizontalScrollBar().maximum(), 0)
                panel.show_requests([], [])
                self.assertEqual(panel.layout().spacing(), spacing)
            finally:
                panel.backend.shutdown()
                host.close()

    def test_every_other_request_stays_as_it_was(self):
        maintenance = dict(held(), operation='restart-watch', title='Wächter neu starten', body=None)
        proposal = dict(kind='proposal', id=str(uuid4()), title='Notiz ändern', body='Neu', before={'a': 1})
        first, second = self.listed(self.backend(), maintenance, proposal)
        self.assertNotIn('heading', first)
        self.assertEqual(first['patterns'], ['Wächter neu starten', 'Exa (mcp.exa.ai)', 'restart-watch', '{}', 'null'])
        self.assertEqual(second['patterns'], ['Notiz ändern', '', '', '{"a": 1}', '"Neu"'])

    def test_assistant_and_files_draw_the_card_and_the_click_sends_only_her_answer(self):
        from PySide6.QtCore import QSettings
        from PySide6.QtGui import QPalette, QTextFormat
        from PySide6.QtTest import QTest
        from PySide6.QtWidgets import QLabel, QPushButton, QTextEdit, QVBoxLayout, QWidget
        from appearance import apply_design
        from assistant import ChatPanel
        from desktop_backend import PREFIX, _workers
        from studio_chat import StudioChat
        for kind, sheet in ((ChatPanel, 'files.qss'), (StudioChat, 'studio.qss')):
            for caption, allow in (('Einmal erlauben', True), ('Ablehnen', False)):
                with self.subTest(kind.__name__, caption=caption), tempfile.TemporaryDirectory() as tmp, \
                        patch('desktop_backend.DesktopBackend.refresh_sessions'):
                    host = QWidget()
                    host.setStyleSheet(Path(__file__).with_name(sheet).read_text())
                    box = QVBoxLayout(host)
                    panel = kind(tmp, parent=host, settings=QSettings(tmp + '/assistant.ini', QSettings.IniFormat))
                    box.addWidget(panel)
                    backend, task, sent = panel.backend, str(uuid4()), []
                    try:
                        host.resize(720, 800)
                        host.show()
                        backend.execution, backend.binding = 'server', 'bound'
                        backend.session = PREFIX + 'bound/' + task
                        row = held()
                        backend._apply_response((backend.generation, 'approvals', [row], False))
                        QTest.qWait(150)
                        content = panel.requests.widget()
                        self.assertEqual([w.text() for w in content.findChildren(QLabel) if w.text()], ['Websuche'])
                        detail, = content.findChildren(QTextEdit)
                        self.assertEqual(detail.toPlainText().split('\n'),
                                         [EXPLAINS, 'Suchfrage', QUERY, 'Geht an', 'Exa (mcp.exa.ai)'])
                        self.assertEqual(detail.font().pixelSize(), 14)
                        block = detail.document().begin().next().next()
                        self.assertEqual(block.text(), QUERY)
                        style = block.begin().fragment().charFormat()
                        self.assertIsNone(style.property(QTextFormat.FontPixelSize))
                        self.assertFalse(style.hasProperty(QTextFormat.ForegroundBrush))
                        label = detail.document().begin().next().begin().fragment().charFormat()
                        self.assertEqual(label.property(QTextFormat.FontPixelSize), 12)
                        self.assertEqual(label.foreground().color(), self.app.palette().color(QPalette.PlaceholderText))

                        def field():
                            # As on the web: one frame in the theme's line colour, around the query and nothing else.
                            frame, = detail.document().rootFrame().childFrames()
                            query = detail.document().begin().next().next()
                            self.assertEqual((frame.firstPosition(), frame.lastPosition()),
                                             (query.position(), query.position() + query.length() - 1))
                            style = frame.frameFormat().toFrameFormat()
                            self.assertEqual(style.border(), 1)
                            self.assertEqual(style.borderBrush().color(), self.app.palette().color(QPalette.Mid))
                            self.assertEqual(query.begin().fragment().charFormat().fontFamilies(), ['monospace'])
                            self.assertEqual(detail.toPlainText().split('\n'),
                                             [EXPLAINS, 'Suchfrage', QUERY, 'Geht an', 'Exa (mcp.exa.ai)'])
                            self.assertGreaterEqual(detail.height(), detail.document().size().height())
                            self.assertLessEqual(detail.document().size().width(), detail.viewport().width())

                        field()
                        # The frame follows a theme that changes under an open request.
                        design = self.app.property('lumenDesign')
                        try:
                            apply_design(self.app, 'atelier')
                            QTest.qWait(40)
                            field()
                        finally:
                            apply_design(self.app, design)
                            QTest.qWait(40)
                        # A low window gives the area as much as it may have, so that the answers stay in view.
                        self.assertEqual(panel.requests.sizeHint().height(), panel.requests.maximumHeight())
                        # The card stays together: its text follows right below the heading, however tall the area is.
                        title, = [w for w in content.findChildren(QLabel) if w.text()]
                        self.assertLessEqual(title.height(), title.sizeHint().height() + 2)
                        self.assertLessEqual(detail.geometry().top() - title.geometry().bottom(), 12)
                        # Nothing of the query is cut or runs off sideways.
                        self.assertGreaterEqual(detail.height(), detail.document().size().height())
                        self.assertEqual(panel.requests.horizontalScrollBar().maximum(), 0)
                        buttons = {b.text(): b for b in content.findChildren(QPushButton)}
                        self.assertEqual(list(buttons), ['Ablehnen', 'Einmal erlauben'])

                        def decide(config, path, body, **_):
                            sent.append((path, body))
                            return dict(state='queued' if body['allow'] else 'declined'), 'used'

                        with patch('desktop_backend.connection', return_value=(dict(server='https://synthetic.invalid'), 'bound')), \
                                patch('lumen_connect.request_seated', side_effect=decide), patch.object(backend, 'poll'):
                            buttons[caption].click()
                            until = time.monotonic() + 5
                            while (_workers or not panel.requests.isHidden()) and time.monotonic() < until:
                                self.app.processEvents()
                                time.sleep(.01)
                        self.assertEqual(sent, [('/bridge/tasks/' + task + '/approvals/tool/' + row['id'], dict(allow=allow))])
                        # The answered search leaves: its run goes on, and requests are not read again until it waits or ends.
                        self.assertTrue(panel.requests.isHidden())
                        self.assertEqual(backend.permissions, [])
                    finally:
                        backend.shutdown()
                        host.close()
        # Without a query there is nothing to allow.
        with tempfile.TemporaryDirectory() as tmp, patch('desktop_backend.DesktopBackend.refresh_sessions'):
            panel = ChatPanel(tmp, settings=QSettings(tmp + '/assistant.ini', QSettings.IniFormat))
            try:
                panel.backend.execution = 'server'
                panel.backend._apply_response((panel.backend.generation, 'approvals', [held(query='')], False))
                self.assertEqual([b.text() for b in panel.requests.widget().findChildren(QPushButton)], ['Ablehnen'])
                with patch.object(panel.backend, '_run') as run:
                    panel.backend.permission_reply(panel.backend.permissions[0]['id'], True)
                run.assert_not_called()
            finally:
                panel.backend.shutdown()
                panel.close()


# What both Qt Quick surfaces must show, read from the drawn items.
QML_CHECKS = '''
def walk(item):
    yield item
    for child in item.childItems():
        yield from walk(child)
def drawn(root):
    return [i for i in walk(root) if i.isVisible()]
def lines(root):
    return [i for i in drawn(root) if i.objectName() == 'requestLine']
def texts(root):
    return [str(i.property('text')) for i in drawn(root) if i.property('text')]
def check(root, size, text, muted, border):
    shown = lines(root)
    assert [i.property('text') for i in shown] == [EXPLAINS_EN, 'Search query', QUERY, 'Sent to', 'Exa (mcp.exa.ai)'], texts(root)
    for index, line in enumerate(shown):
        quiet = index in (1, 3)
        assert line.property('font').pixelSize() == (12 if quiet else size), (index, line.property('font').pixelSize(), size)
        assert line.property('color').name() == (muted if quiet else text), (index, line.property('color').name())
        assert not line.property('truncated') and line.property('contentHeight') <= line.height() + 1, index
        assert line.property('contentWidth') <= line.width() + 1, index
    assert shown[2].property('lineCount') > 1
    # The query alone stands in a field of its own, as on the web: a frame in the theme's line colour with the
    # text inside it, in a fixed-width font.
    for index, line in enumerate(shown):
        frame, inside = line.property('background'), index == 2
        assert frame.isVisible() == inside, index
        assert (line.property('font').family() == 'monospace') == inside, (index, line.property('font').family())
        assert (line.property('leftPadding'), line.property('topPadding')) == ((12, 8) if inside else (0, 0)), index
    frame = shown[2].property('background')
    assert (frame.width(), frame.height()) == (shown[2].width(), shown[2].height())
    assert QQmlProperty(frame, 'border.color').read().name() == border
    assert QQmlProperty(frame, 'border.width').read() == 1
    assert not any('Run an action' in value or '{}' in value or value == 'search' for value in texts(root)), texts(root)
def button(root, caption):
    found = [i for i in drawn(root) if i.property('text') == caption and i.metaObject().indexOfSignal('clicked()') >= 0]
    assert len(found) == 1, (caption, texts(root))
    return found[0]
def click(window, item):
    QTest.mouseClick(window, Qt.LeftButton, Qt.NoModifier, item.mapToScene(QPointF(item.width() / 2, item.height() / 2)).toPoint())
    QTest.qWait(60)
'''
PREAMBLE = 'from PySide6.QtQml import QQmlProperty\nfrom test_held_search_card import EXPLAINS_EN, QUERY, computer, held\n'


class QtQuickSurfaceTest(unittest.TestCase):
    run_qt6 = search_tests.Qt6SearchTest.run_qt6

    def test_the_search_window_draws_the_card_and_passes_her_click_on(self):
        self.run_qt6(PREAMBLE + '''
import tempfile
from unittest.mock import patch
from PySide6.QtCore import QPointF, Qt
from PySide6.QtGui import QGuiApplication
from PySide6.QtTest import QTest
from search_controller import SearchController
from search_qml import create_window
''' + QML_CHECKS + '''
app = QGuiApplication([]); app.setQuitOnLastWindowClosed(False)
with tempfile.TemporaryDirectory() as tmp, patch('desktop_backend.DesktopBackend.refresh_sessions'):
    c = SearchController(tmp, applications=[]); engine, window = create_window(app, c)
    try:
        c.show_conversation(); window.show(); window.resize(900, 900)
        row = held()
        c.backend.execution = 'server'
        c.backend._apply_response((c.backend.generation, 'approvals', [row], False)); QTest.qWait(300)
        root = window.contentItem()
        check(root, c.theme['fontSize'], c.theme['text'], c.theme['muted'], c.theme['border'])
        assert 'Web search' in texts(root) and 'Allow this action?' not in texts(root), texts(root)
        with patch.object(c.backend, 'permission_reply') as reply:
            click(window, button(root, 'Allow once')); click(window, button(root, 'Deny'))
        assert [call.args for call in reply.call_args_list] == [('tool:' + row['id'], True), ('tool:' + row['id'], False)], reply.call_args_list
        c.backend._apply_response((c.backend.generation, 'approvals', [held(query='')], False)); QTest.qWait(200)
        assert 'Allow once' not in texts(root) and button(root, 'Deny')
        c.backend._apply_response((c.backend.generation, 'approvals', [computer()], False)); QTest.qWait(200)
        assert 'Allow once' not in texts(root) and button(root, 'Allow for this task'), texts(root)
    finally:
        c.shutdown(); window.hide()
''', timeout=60)

    def test_the_top_bar_draws_the_card_and_passes_her_click_on(self):
        from test_topbar_pane import HOST
        host = HOST.replace('property var permissions: []', 'property var permissions: host.snapshot.permissions || []\n'
                            '            function permission_reply(identity, allow) {host.log = host.log.concat([[identity, allow]])}')
        self.run_qt6(PREAMBLE + '''
import shutil, tempfile
from pathlib import Path
from PySide6.QtCore import QObject, QPointF, QUrl, Qt, Slot
from PySide6.QtGui import QGuiApplication
from PySide6.QtQml import QQmlComponent, QQmlEngine
from PySide6.QtQuick import QQuickWindow
from PySide6.QtTest import QTest
from desktop_backend import tool_card, search_card
''' + QML_CHECKS + '''
app = QGuiApplication([])
root = Path(tempfile.mkdtemp())
for name in ('ConversationPane.qml', 'BarButton.qml'):
    shutil.copy(Path('../native/topbar') / name, root / name)
(root / 'search').symlink_to(Path('qml/search').resolve())
kirigami = root / 'org/kde/kirigami'; kirigami.mkdir(parents=True)
(kirigami / 'qmldir').write_text('module org.kde.kirigami\\nIcon 1.0 Icon.qml\\nsingleton Units 1.0 Units.qml\\n')
(kirigami / 'Icon.qml').write_text('import QtQuick\\nItem {property var source; property bool isMask; property color color}\\n')
(kirigami / 'Units.qml').write_text('pragma Singleton\\nimport QtQuick\\nQtObject {readonly property int shortDuration: 0; readonly property int longDuration: 0}\\n')
(root / 'Host.qml').write_text(%r)
class Panel(QObject):
    @Slot(QObject, str)
    def tooltip(self, item, text): pass
engine = QQmlEngine(); engine.addImportPath(str(root))
panel = Panel(); engine.rootContext().setContextProperty('panelData', panel)
component = QQmlComponent(engine, QUrl.fromLocalFile(str(root / 'Host.qml')))
window = component.create()
assert window is not None, [error.toString() for error in component.errors()]
window.setProperty('height', 800)
row = held()
card = dict(search_card(row), label='Run an action')
window.setProperty('snapshot', dict(permissions=[card])); QTest.qWait(300)
surface = window.contentItem()
check(surface, 14, '#eff1f3', '#aab1ba', '#393e45')
assert 'Web search' in texts(surface) and 'Aktion erlauben?' not in texts(surface), texts(surface)
click(window, button(surface, 'Einmal erlauben')); click(window, button(surface, 'Ablehnen'))
log = window.property('log'); log = log.toVariant() if hasattr(log, 'toVariant') else log
assert [entry for entry in log if str(entry[0]).startswith('tool:')] == [['tool:' + row['id'], True], ['tool:' + row['id'], False]], log
window.setProperty('snapshot', dict(permissions=[dict(search_card(held(query='')), label='')])); QTest.qWait(200)
assert 'Einmal erlauben' not in texts(surface) and button(surface, 'Ablehnen')
window.setProperty('snapshot', dict(permissions=[dict(tool_card(computer()), label='')])); QTest.qWait(200)
assert 'Einmal erlauben' not in texts(surface) and button(surface, 'Allow for this task'), texts(surface)
''' % host, timeout=60)

    def test_the_compiled_top_bar_carries_every_search_component_its_pane_draws(self):
        native = Path(__file__).resolve().parents[1] / 'native/topbar'
        components = Path(__file__).with_name('qml') / 'search'
        names = {path.stem for path in components.glob('*.qml')}
        listed = set(re.findall(r'\$\{SEARCH_ROOT\}/(\w+)\.qml', (native / 'CMakeLists.txt').read_text()))
        used = set(re.findall(r'\bSearch\.(\w+)\s*\{', (native / 'ConversationPane.qml').read_text()))
        waiting = list(used)
        while waiting:
            source = (components / (waiting.pop() + '.qml')).read_text()
            for name in names - used:
                if re.search(r'\b' + name + r'\s*\{', source):
                    used.add(name)
                    waiting.append(name)
        self.assertIn('RequestLines', used)
        self.assertEqual(used - listed, set())


if __name__ == '__main__':
    unittest.main()
