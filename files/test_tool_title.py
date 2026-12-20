"""A tool step is named by the `label` the Server gives it or by the title the engine gave the step, never by the
tool's own name (`lumen_…`), and the desktop keeps no table of tool names."""
import ast
import json
import re
import unittest
from pathlib import Path

import test_search_qml as search_tests
from lumen_i18n import tr

FILES = Path(__file__).resolve().parent
# How the engine names a tool of Lumen: its own prefix, then the Server's name.
RAW = 'cachyos_lumen_mail_read'


def step(status='running', **fields):
    return dict(type='tool', tool=RAW, state=dict(status=status, **fields.pop('state', {})), **fields)


class NamingTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from PySide6.QtGui import QGuiApplication
        cls.app = QGuiApplication.instance() or QGuiApplication([])

    def test_the_label_comes_first_then_the_title_of_the_engine_then_a_plain_word(self):
        from tool_title import named, tool_title
        self.assertEqual(tool_title(step(label='Mail lesen', state=dict(title='Anderer Titel'))), 'Mail lesen')
        self.assertEqual(tool_title(step(state=dict(title='Quelle geprüft'))), 'Quelle geprüft')
        self.assertEqual(tool_title(step()), tr('Werkzeug'))
        self.assertIsNone(named(step()))
        # No name, no title: no text either, whatever else the part carries.
        for part in (step(label=''), step(label=7), step(state=dict(title='  ')), dict(type='tool'),
                     dict(type='tool', tool=RAW, state='running')):
            with self.subTest(part=part):
                self.assertEqual(tool_title(part), tr('Werkzeug'))

    def test_a_title_that_is_only_the_name_of_the_tool_is_no_title(self):
        from tool_title import tool_title
        # The whole name, its end after the key of the connection, a name of Lumen's own.
        for title in (RAW, 'mail_read', 'lumen_mail_read', 'lumen-server_lumen_tool_call'):
            with self.subTest(title=title):
                self.assertEqual(tool_title(step(state=dict(title=title))), tr('Werkzeug'))
        self.assertEqual(tool_title(dict(type='tool', state=dict(title='lumen_mail_read'))), tr('Werkzeug'))
        # What may be a person's own words stays: a file name inside a sentence, a name without an extension.
        for title in ('Datei notes_alt.txt gelesen', 'notes_alt', 'grep_muster'):
            with self.subTest(title=title):
                self.assertEqual(tool_title(step(state=dict(title=title))), title)

    def test_the_chat_and_the_search_show_what_runs_by_that_title(self):
        from tool_title import running
        parts = [step('running', label='Mail lesen'), step('pending'), step('completed', label='Fertig'),
                 dict(type='text', text='Antwort'), step('running', state=dict(title='lumen_mail_read'))]
        self.assertEqual(running(parts), ['Mail lesen', tr('Werkzeug'), tr('Werkzeug')])

    def test_the_search_conversation_names_a_running_tool_without_its_own_name(self):
        from search_document import message_rows
        answer = dict(info=dict(role='assistant', id='a'), parts=[step('running'), step('pending', label='Mail lesen')])
        rows, _ = message_rows([answer])
        activity = rows[-1]['activity']
        self.assertNotIn('lumen_', activity)
        self.assertNotIn(RAW, activity)
        self.assertEqual(activity, tr('Werkzeug') + ' · Mail lesen')

    def test_the_studio_stream_names_a_tool_without_its_own_name(self):
        from studio_preview import model_stream
        message = lambda *parts: dict(info=dict(role='assistant', parentID='turn'), parts=list(parts))
        stream = model_stream([message(step('running'), step('completed', label='Mail lesen', state=dict(output='ok')),
                                       step('error', state=dict(title='lumen_mail_read', error='nein')))], 'turn')
        self.assertNotIn('lumen_', stream)
        self.assertNotIn(RAW, stream)
        self.assertIn('Mail lesen', stream)
        self.assertIn(tr('Werkzeug'), stream)
        self.assertIn('nein', stream)


class TopbarTest(unittest.TestCase):
    run_qt6 = search_tests.Qt6SearchTest.run_qt6

    def test_the_steps_of_the_conversation_never_carry_the_name_of_a_tool(self):
        self.run_qt6('''
import io, tempfile
from PySide6.QtGui import QGuiApplication
from search_controller import SearchController
from topbar_conversation import ConversationPipe
app = QGuiApplication([])
raw = 'cachyos_lumen_mail_read'
with tempfile.TemporaryDirectory() as tmp:
    c = SearchController(tmp, applications=[])
    try:
        pipe = ConversationPipe(c, io.StringIO())
        c.backend.messages = [dict(info=dict(role='assistant', id='a'), parts=[
            dict(type='tool', tool=raw, state=dict(status='running')),
            dict(type='tool', tool=raw, label='Read mail', state=dict(status='completed')),
            dict(type='tool', tool=raw, state=dict(status='completed', title='Source checked'))])]
        steps = pipe.snapshot()['steps']
        assert [s['title'] for s in steps] == ['Tool', 'Read mail', 'Source checked'], steps
        assert [s['status'] for s in steps] == ['running', 'completed', 'completed'], steps
        assert 'lumen_' not in str(steps)
    finally:
        c.shutdown()
''')


class NoTableTest(unittest.TestCase):
    # What these read of a tool part is not shown to a person: they find a view of the engine (`rich_result.py`,
    # `studio_results.py`) among its tool parts, and `tool_title.py` compares a title with the name.
    FUNCTIONAL = {'tool_title.py', 'rich_result.py', 'studio_results.py'}

    def modules(self):
        return [path for path in sorted(FILES.glob('*.py')) if not path.name.startswith('test_')]

    def test_no_text_of_the_desktop_is_made_of_the_name_of_a_tool(self):
        reads = []
        for path in self.modules():
            if path.name in self.FUNCTIONAL:
                continue
            for node in ast.walk(ast.parse(path.read_text(encoding='utf-8'))):
                if (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr == 'get'
                        and node.args and isinstance(node.args[0], ast.Constant) and node.args[0].value == 'tool'
                        or isinstance(node, ast.Subscript) and isinstance(node.slice, ast.Constant)
                        and node.slice.value == 'tool'):
                    reads.append(f'{path.name}:{node.lineno}')
        self.assertEqual(reads, [], 'name a tool step with tool_title.tool_title, not with its tool name')

    def test_the_desktop_has_no_table_from_names_of_tools_to_words(self):
        tables = []
        for path in self.modules():
            for node in ast.walk(ast.parse(path.read_text(encoding='utf-8'))):
                for key, value in zip(node.keys, node.values) if isinstance(node, ast.Dict) else ():
                    if (isinstance(key, ast.Constant) and isinstance(key.value, str) and key.value.startswith('lumen_')
                            and (isinstance(value, ast.Constant) and isinstance(value.value, str)
                                 or isinstance(value, ast.Call) and isinstance(value.func, ast.Name) and value.func.id == 'tr')):
                        tables.append(f'{path.name}:{node.lineno}')
        self.assertEqual(tables, [], 'the Server says how its tools are called (`label`)')

    def test_no_catalogue_entry_translates_the_name_of_a_tool(self):
        names = [f'{path.name}: {source}' for path in sorted((FILES / 'translations' / 'en').glob('*.json'))
                 for source in json.loads(path.read_text(encoding='utf-8')) if re.fullmatch(r'[a-z0-9-]*lumen_[a-z0-9_]+', source)]
        self.assertEqual(names, [])

    def test_a_held_change_of_the_server_shows_what_it_says_and_no_name(self):
        from desktop_backend import tool_card
        card = tool_card(dict(kind='tool', id='1', tool='lumen_chat_write', title='Nachricht senden?', body='Hallo',
                              lines=[dict(label='Bereits ausgeführt', text='Nachricht an einen Chat senden')]))
        self.assertNotIn('lumen_', json.dumps(card))
        self.assertIn('Nachricht an einen Chat senden', card['patterns'])


if __name__ == '__main__':
    unittest.main()
