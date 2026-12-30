"""Locale resolution, catalogs and user-content preservation."""
import ast
import collections
import json
import re
import os
from pathlib import Path
import string
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch
import lumen_i18n as i18n

ROOT = Path(__file__).resolve().parents[1]


RUST_TR = re.compile(r'\btr(_args)?\(\s*"((?:[^"\\]|\\.)*)"', re.S)


def rust_literal(text):
    """The value of a Rust string literal's body: escapes, and a backslash before a line break."""
    text = re.sub(r'\\\n\s*', '', text)
    return re.sub(r'\\(u\{([0-9a-fA-F]+)\}|.)', lambda m: chr(int(m[2], 16)) if m[2] else
                  {'n': '\n', 't': '\t', 'r': '\r', '0': '\0'}.get(m[1], m[1]), text)


def rust_messages():
    """`tr("…")` and `tr_args("…", …)` in the desktop service: (file:line, text, has arguments)."""
    for path in sorted((ROOT/'native/service/src').rglob('*.rs')):
        source = path.read_text().split('\n#[cfg(test)]\nmod tests')[0]
        for match in RUST_TR.finditer(source):
            yield f'{path.name}:{source.count(chr(10), 0, match.start()) + 1}', rust_literal(match[2]), bool(match[1])


def placeholders(text):
    fields = collections.Counter()
    for literal, field, spec, conversion in string.Formatter().parse(text):
        if field is not None:
            fields[(field, conversion, spec)] += 1
    return fields


class LocalizationTest(unittest.TestCase):
    def tearDown(self):
        i18n.language.cache_clear(); i18n.catalog.cache_clear()

    def test_language_override_settings_and_system_fallback(self):
        for override, saved, system, expected in [
            ('en', 'de', 'de_CH', 'en'), ('de', 'en', 'en_GB', 'de'),
            ('', 'en', 'de_CH', 'en'), ('', 'de', 'en_GB', 'de'),
            ('', 'system', 'de_CH', 'de'), ('', 'system', 'en_GB', 'en'),
            ('', 'system', 'fr_CH', 'en'), ('invalid', 'en', 'de_CH', 'en')]:
            with self.subTest(override=override, saved=saved, system=system):
                i18n.language.cache_clear()
                with patch.dict(os.environ, {'LUMEN_LANGUAGE': override}), patch.object(i18n, 'saved_language', return_value=saved), patch.object(i18n, 'system_language', return_value=system[:2] if system[:2] == 'de' else 'en'):
                    self.assertEqual(i18n.language(), expected)

    def test_worker_without_qt_reads_shared_preference_and_environment(self):
        with tempfile.TemporaryDirectory() as tmp:
            config = Path(tmp) / 'Lumen' / 'Assistant.conf'
            config.parent.mkdir()
            script = '''
import importlib.abc, sys
class NoQt(importlib.abc.MetaPathFinder):
    def find_spec(self, fullname, path=None, target=None):
        if fullname == 'PySide6' or fullname.startswith('PySide6.'):
            raise ModuleNotFoundError(fullname)
sys.meta_path.insert(0, NoQt())
from lumen_i18n import language, tr
print(language())
print(tr('Bilder'))
'''
            for saved, override, locale, expected in [
                ('en', '', 'de_CH.UTF-8', 'en\nPictures\n'),
                ('de', '', 'en_US.UTF-8', 'de\nBilder\n'),
                ('en', 'de', 'en_US.UTF-8', 'de\nBilder\n'),
                ('system', '', 'de_CH.UTF-8', 'de\nBilder\n'),
                ('system', '', 'fr_CH.UTF-8', 'en\nPictures\n')]:
                with self.subTest(saved=saved, override=override, locale=locale):
                    config.write_text('[General]\nuiLanguage=' + saved + '\n')
                    env = dict(os.environ, PYTHONPATH=str(ROOT / 'files'),
                               XDG_CONFIG_HOME=tmp, LUMEN_LANGUAGE=override, LC_ALL=locale)
                    result = subprocess.run([sys.executable, '-c', script], env=env,
                                            text=True, capture_output=True, timeout=10)
                    self.assertEqual(result.returncode, 0, result.stderr)
                    self.assertEqual(result.stdout, expected)

    def test_workers_keep_window_language_without_changing_new_app_environment(self):
        with patch.dict(os.environ, {'LUMEN_LANGUAGE': ''}), patch.object(i18n, 'saved_language', return_value='de') as preference:
            self.assertEqual(i18n.language(), 'de')
            preference.return_value = 'en'
            self.assertEqual(i18n.worker_environment(LUMEN_DATA='/example')['LUMEN_LANGUAGE'], 'de')
            process = i18n.worker_process(None)
            self.assertEqual(process.processEnvironment().value('LUMEN_LANGUAGE'), 'de')
            self.assertEqual(os.environ['LUMEN_LANGUAGE'], '')
            # Children that load ONNX Runtime (Piper, Qwen) write no device identifier below HOME.
            self.assertEqual(i18n.worker_environment()['ORT_DISABLE_TELEMETRY'], '1')
            self.assertEqual(process.processEnvironment().value('ORT_DISABLE_TELEMETRY'), '1')
            i18n.language.cache_clear()  # A newly launched app sees the changed preference.
            self.assertEqual(i18n.language(), 'en')

    def test_templates_preserve_user_text_and_fall_back_safely(self):
        with patch.object(i18n, 'language', return_value='en'), patch.object(i18n, 'catalog', return_value={
            'Öffne {0}': 'Open {0}', 'Wert {0:.1f}': 'Value {0:.1f}',
            'Hallo {name}': 'Hello {name}', 'Fehler {0}': 'Error {missing}'}):
            self.assertEqual(i18n.tr('Öffne {0}', 'Neue Notiz {private}.md'), 'Open Neue Notiz {private}.md')
            self.assertEqual(i18n.tr('Wert {0:.1f}', 1.25), 'Value 1.2')
            self.assertEqual(i18n.tr('Hallo {name}', name='Änne'), 'Hello Änne')
            self.assertEqual(i18n.tr('Fehler {0}', 'Original'), 'Fehler Original')
            self.assertEqual(i18n.tr('Not yet translated'), 'Not yet translated')
        with patch.object(i18n, 'language', return_value='de'):
            self.assertEqual(i18n.tr('Öffne {0}', 'Datei'), 'Öffne Datei')

    def test_connector_says_every_sentence_in_the_persons_language(self):
        import lumen_connect
        with patch.object(i18n, 'language', return_value='en'):
            with self.assertRaisesRegex(ValueError, '^Invalid connection request[.]$'):
                lumen_connect.parse_pairing_uri('https://example.invalid')
        with patch.object(i18n, 'language', return_value='de'):
            with self.assertRaisesRegex(ValueError, '^Ungültige Verbindungsanfrage[.]$'):
                lumen_connect.parse_pairing_uri('https://example.invalid')
        # No German sentence stands outside `t(de, en)` or `tr(…)`.
        tree = ast.parse((ROOT / 'files/lumen_connect.py').read_text())
        spoken = {id(part) for node in ast.walk(tree)
                  if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id in ('t', 'tr') and node.args
                  for part in ast.walk(node.args[0])}
        german = re.compile(r'[äöüÄÖÜß„]|\b(nicht|wurde|ist|Bitte|Verbunden|Sicherung|Server meldet|Lumen-Verbindung|gespeichert)\b')
        self.assertEqual([f'{node.lineno}: {node.value}' for node in ast.walk(tree)
                          if isinstance(node, ast.Constant) and isinstance(node.value, str)
                          and id(node) not in spoken and german.search(node.value)], [])

    def test_single_actions_use_erlauben_and_allow(self):
        # Keep actual yes/no answers and lasting grants (folders, devices, sharing).
        old = {
            'files/desktop_backend.py': ('mit deinem Ja', 'Dein Ja gilt', 'Freigabe nicht bestätigt'),
            'files/computer_dialog.py': ('ohne einzelnes Ja', 'without a yes each time'),
            'files/lumen_connect_gui.py': (
                'bevor du zustimmst', 'before you approve', 'Bestätige den Start', 'Confirm launching',
                'Nur diese Datei wird freigegeben', 'Only this file is shared', 'Vorschau-Freigabe',
                'preview consent', 'Erst mit deiner Bestätigung', 'after your confirmation',
                'Serveränderungen am Desktop freigeben', 'Approve server changes on desktop'),
            'files/lumen_connect.py': ('Die Freigabe ist nicht mehr aktuell.',),
            'files/screen_companion.py': ('Dieses Bild freigeben',),
            'files/screen_capture.py': ('KDE hat die Aufnahme nicht freigegeben',),
            'files/transfer_followup.py': ('Die Freigabe zum Fortsetzen',),
            'files/plan_dialog.py': ('Diese Schritte und Ordner freigeben', 'Freigabe gilt für genau'),
            'files/task_controller.py': ('Wiederholung freigegeben', 'Schritte und Ordner im Lumen-Dialog freigegeben'),
            'files/assistant.py': ('Werkzeugfreigaben in diesem Fenster automatisch erlauben',),
            'files/qml/search/Search.qml': ('Werkzeugfreigaben automatisch erlauben',),
            'files/studio_chat.py': ('Mit Freigaben', 'Automatische Freigabe'),
            'files/system_app.py': ('ohne meine Freigabe',),
            'files/note_reviews.py': ('Wartet auf deine Freigabe',),
            'files/lumen_mcp_tools.py': ('or approving anything', 'or approve it', 'Native user approval required'),
            'bin/lumen_mcp.py': ('Keine Ausführungsfreigabe', 'Keine Ausführung ohne Freigabe'),
            'files/topbar_activity.py': ('Freigaben gerade nicht lesbar', 'Diese Freigabe ist nicht mehr offen'),
            'native/topbar/Topbar.qml': ('Freigabe nötig', 'Freigaben prüfen'),
            'native/topbar/ActivityMenu.qml': ('Keine offenen Freigaben', 'Freigaben bleiben erreichbar'),
            'native/topbar/QuickMenu.qml': ('weitere Freigaben',),
            'LUMEN-GUIDE.md': ('ohne einzelnes Ja', 'das Ja gilt', 'genehmigte Systemaktionen'),
            'native/service/README.md': ('her yes counts', 'nor at a yes'),
            'SECURITY.md': ('cannot give her yes',),
            'packaging/desktop-release.json': ('what your yes covers', 'without a yes each time'),
        }
        for name, phrases in old.items():
            text = ' '.join((ROOT / name).read_text().split())
            for phrase in phrases:
                with self.subTest(file=name, phrase=phrase):
                    self.assertFalse(phrase in text, phrase)
        catalog = i18n.catalog()
        for phrase in ('mit deinem Ja', 'Dein Ja gilt', 'Freigabe nicht bestätigt', 'Freigabe nötig',
                       'Wiederholung freigegeben', 'Dieses Bild freigeben', 'Mit Freigaben'):
            self.assertFalse(any(phrase in key for key in catalog), phrase)
        for phrase in ('your yes', 'Approval needed', 'This approval is no longer pending'):
            self.assertFalse(any(phrase.lower() in value.lower() for value in catalog.values()), phrase)

    def test_catalogs_have_valid_templates_and_no_conflicts(self):
        templates = set()
        for folder in ('files', 'agent-app'):
            for path in (ROOT/folder).glob('*.py'):
                if path.name.startswith('test_'): continue
                for node in ast.walk(ast.parse(path.read_text())):
                    if (isinstance(node, ast.Call) and isinstance(node.func, ast.Name)
                            and node.func.id == 'tr' and node.args
                            and (len(node.args) > 1 or node.keywords)
                            and isinstance(node.args[0], ast.Constant)):
                        templates.add(node.args[0].value)
        templates.update(text for _, text, arguments in rust_messages() if arguments)
        values = {}
        for path in sorted((ROOT/'files/translations/en').glob('*.json')):
            for source, target in json.loads(path.read_text()).items():
                with self.subTest(catalog=path.name, source=source):
                    self.assertIsInstance(target, str); self.assertTrue(target)
                    if source in values: self.assertEqual(values[source], target, 'Conflicting catalog entry')
                    values[source] = target
                    # No-argument messages may contain literal JSON/shell braces.
                    if source in templates:
                        self.assertEqual(placeholders(source), placeholders(target))

    def test_the_notification_centre_has_its_english_words(self):
        folder = ROOT/'plasmoid/contents/ui'
        english = set(re.findall(r'^\s*"((?:[^"\\]|\\.)*)"\s*:', (folder/'Translations.js').read_text(), re.M))
        shown = set()
        for path in folder.glob('*.qml'):
            shown.update(re.findall(r'\b(?:tr\(\s*|label:)"((?:[^"\\]|\\.)+)"', path.read_text()))
        self.assertIn('Offen', shown)
        self.assertEqual(sorted(shown - english), [])

    def test_buttons_and_menus_keep_their_ampersand(self):
        # Qt takes a single "&" in a button or menu for a keyboard shortcut and underlines what follows.
        bare = re.compile(r"(?:QPushButton\(|\bbutton\(|addButton\(|addAction\(|addMenu\(|self\.launcher\(\w+,)\s*"
                          r"tr\('[^'\n]*& [^'\n]*'\)(?!\.replace)")
        self.assertEqual([f'{path.name}: {found[0]}' for path in (ROOT/'files').glob('*.py')
                          if not path.name.startswith('test_') for found in bare.finditer(path.read_text())], [])

    def test_marked_source_messages_have_english_catalog_entries(self):
        values = i18n.catalog(); missing = []; assembled = []
        for folder in ('files', 'agent-app'):
            for path in (ROOT/folder).glob('*.py'):
                if path.name.startswith('test_') or path.name == 'lumen_i18n.py': continue
                for node in ast.walk(ast.parse(path.read_text())):
                    if not isinstance(node, ast.Call) or not isinstance(node.func, ast.Name) or node.func.id != 'tr' or not node.args: continue
                    source = node.args[0]
                    if isinstance(source, ast.JoinedStr): assembled.append(f'{path.name}:{node.lineno}')
                    if isinstance(source, ast.Constant) and isinstance(source.value, str) and source.value not in values:
                        missing.append(f'{path.name}:{node.lineno}: {source.value}')
        self.assertEqual(assembled, [], 'Format translated templates before inserting user text')
        # The desktop service translates with the same catalogue (native/service/src/texts.rs).
        rust = list(rust_messages())
        self.assertGreater(len(rust), 30)
        missing += [f'{where}: {text}' for where, text, _ in rust if text not in values]
        self.assertEqual(missing, [])


if __name__ == '__main__': unittest.main()
