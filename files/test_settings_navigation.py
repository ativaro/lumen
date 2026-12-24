import os
from pathlib import Path
import tempfile
import time
import unittest
from unittest.mock import patch
from PySide6.QtCore import QSettings, Qt, QCoreApplication, QEvent
from PySide6.QtGui import QPalette
from PySide6.QtWidgets import (QAbstractButton, QAbstractSpinBox, QApplication, QComboBox, QDialog, QFormLayout, QLabel, QLineEdit, QMessageBox,
    QPushButton, QTabWidget, QWidget)
from PySide6.QtTest import QTest
from app import create_app
from appearance import apply_design
import desktop_design
from settings_dialog import SettingsDialog


PANORAMA_THEMES = ('glass', 'graphite', 'atelier', 'midnight')


def clipped_texts(page):
    """Visible texts of a settings page that its width or height cuts off (the page must be laid out)."""
    cut = []
    for item in page.findChildren(QLabel) + page.findChildren(QAbstractButton):
        if not item.isVisible() or isinstance(item.parentWidget(), QLineEdit):  # the clear button has no text
            continue
        if isinstance(item, QLabel) and item.wordWrap():
            if item.height() < item.heightForWidth(item.width()):
                cut.append((item.text()[:60], item.height(), item.heightForWidth(item.width())))
        elif item.width() < item.minimumSizeHint().width():
            cut.append((item.text()[:60], item.width(), item.minimumSizeHint().width()))
        if item.mapTo(page, item.rect().topRight()).x() >= page.width():  # runs out of the page to the right
            cut.append((item.text()[:60], 'beyond', page.width()))
    return cut + overlapping(page)


def overlapping(page):
    """Visible controls of one container that lie on top of each other."""
    kinds = (QLabel, QAbstractButton, QComboBox, QLineEdit, QAbstractSpinBox)
    name = lambda item: type(item).__name__ + ' ' + str(getattr(item, 'text', lambda: '')())[:30]
    found = []
    for parent in [page, *page.findChildren(QWidget)]:
        if isinstance(parent, kinds): continue
        shown = [item for item in parent.children() if isinstance(item, kinds) and item.isVisible()]
        found += [(name(first), 'overlaps', name(second)) for number, first in enumerate(shown)
                  for second in shown[number + 1:] if first.geometry().intersects(second.geometry())]
    return found


def laid_out(scroll):
    """What a scroll page cuts off once its layout has settled (status texts arrive after the page opens)."""
    deadline = time.monotonic() + 15
    while True:
        QTest.qWait(10)
        cut = clipped_texts(scroll.widget())
        if scroll.horizontalScrollBar().maximum():
            cut.append(('overflow', scroll.horizontalScrollBar().maximum()))
        if not cut or time.monotonic() > deadline:
            return cut


class SettingsFixture(unittest.TestCase):
    @classmethod
    def setUpClass(cls): cls.app = QApplication.instance() or create_app()

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(); self.addCleanup(self.tmp.cleanup)
        self.env = patch.dict(os.environ, {'LUMEN_DATA':self.tmp.name+'/state'}); self.env.start(); self.addCleanup(self.env.stop)
        self.settings = QSettings(self.tmp.name+'/assistant.ini', QSettings.IniFormat)
        self.files = QSettings(self.tmp.name+'/files.ini', QSettings.IniFormat)
        self.dialog = SettingsDialog(assistant_settings=self.settings, files_settings=self.files, load_system=False)
        self.addCleanup(self.dispose)

    def dispose(self):
        # Entries a test left unsaved would otherwise open the question of the closing window.
        with patch.object(desktop_design, 'ask', return_value=QMessageBox.StandardButton.Discard):
            self.dialog.close()
        self.dialog.deleteLater()
        QCoreApplication.sendPostedEvents(None, QEvent.DeferredDelete)


class SettingsNavigationTest(SettingsFixture):
    def test_system_snapshot_starts_only_on_pages_that_use_it(self):
        with patch.object(SettingsDialog, 'reload') as reload:
            window = SettingsDialog(assistant_settings=self.settings, files_settings=self.files)
            try:
                self.app.processEvents()
                window.open_page(window.network_profiles_page)
                reload.assert_not_called()
                window.open_page(window.appearance_page)
                reload.assert_not_called()
                window.open_page(window.desktop_design_page)
                reload.assert_called_once_with()
                window.desktop = {'themes': {}}
                window.open_page(window.network_profiles_page)
                window.open_page(window.desktop_design_page)
                reload.assert_called_once_with()
            finally:
                window.close()
                window.deleteLater()

    def test_global_search_destinations_resolve_to_the_named_page(self):
        from lumen_i18n import tr
        from settings_destinations import PAGES, requested_page
        d = self.dialog
        self.assertEqual(len({flag for flag, *_ in PAGES}), len(PAGES))
        for flag, _, title, _ in PAGES:
            with self.subTest(flag=flag):
                index = requested_page(d, [flag])
                d.open_page(index)
                self.assertEqual(d.stack.currentIndex(), index)
                self.assertEqual(d.page_info[index]['title'], tr(title))
        self.assertIsNone(requested_page(d, ['--unknown']))
        self.assertEqual(requested_page(d, ['--hidden-wifi']), d.network_profiles_page)
        self.assertEqual(requested_page(d, ['--import-wireguard']), d.network_profiles_page)
        self.assertEqual(requested_page(d, ['--krunner-modules']), d.app_pages['search'])

    def test_help_paths_match_real_settings_pages(self):
        from settings_navigation import help_paths
        sections = {(category['title'], section['title']) for category in self.dialog.navigation.categories
                    for section in category['sections']}
        for topic, path in help_paths().items():
            if topic != 'routines':
                self.assertIn(tuple(path[1:3]), sections)

    def choose(self, title):
        self.app.processEvents()
        entries = [b for b in self.dialog.navigation.overview.findChildren(QPushButton)
                   if b.isVisible() and b.accessibleName().startswith(title + '.')]
        self.assertEqual(len(entries), 1, title)
        QTest.mouseClick(entries[0], Qt.LeftButton)

    def test_short_overviews_match_desktop_routes(self):
        expected = [
            ['Sprache und Darstellung', 'Meldungen und Ruhezeit', 'Hilfe und Diagnose'],
            ['Persönlichkeit', 'Gedächtnis und Lernen', 'KI und Modelle',
             'Spracheingabe und Stimme', 'Lumen Compose', 'Fähigkeiten und Erweiterungen'],
            ['Dateien und Vorschau', 'Gerätesicherungen'],
            ['KDE und Plasma', 'Lumen-Suche', 'Apps auf diesem Desktop', 'Wartung']]
        for index, titles in zip((0, 1, 3, 4), expected):
            with self.subTest(group=index):
                self.assertEqual([r['title'] for r in self.dialog.navigation.categories[index]['sections']], titles)

    def test_the_interface_language_lives_on_the_page_that_is_named_after_it(self):
        d = self.dialog
        appearance = d.stack.widget(d.appearance_page); defaults = d.stack.widget(0)
        self.assertTrue(appearance.isAncestorOf(d.ui_language))
        self.assertFalse(defaults.isAncestorOf(d.ui_language))
        self.assertEqual(d.ui_language.accessibleName(), 'Oberflächensprache')
        # Neither page needs a jump button to the other for it.
        for page in (appearance, defaults):
            self.assertEqual([b.text() for b in page.findChildren(QPushButton) if b.text() == 'Oberflächensprache'], [])
        d.show()
        d.workdir.setText('/'); d.workdir.editingFinished.emit()
        self.assertEqual(self.settings.value('workdir'), '/')
        self.assertIsNone(self.settings.value('uiLanguage'))
        d.ui_language.setCurrentIndex(d.ui_language.findData('en')); d.ui_language.activated.emit(d.ui_language.currentIndex())
        self.assertEqual(self.settings.value('uiLanguage'), 'en')
        self.assertEqual(d.unsaved(), [])
        d.nav_search.setText('Oberflächensprache'); d.navigation.activate_first(); QTest.qWait(10)
        self.assertEqual(d.stack.currentIndex(), d.appearance_page)
        self.assertTrue(d.ui_language.hasFocus())

    def test_system_design_and_topbar_are_their_own_page_below_kde_and_plasma(self):
        d = self.dialog
        self.assertNotEqual(d.desktop_design_page, d.appearance_page)
        appearance = d.stack.widget(d.appearance_page); desktop = d.stack.widget(d.desktop_design_page)
        for control in (d.ui_language, d.apply_appearance, d.text_size, d.content_density, d.enable_frost,
                        *d.theme_buttons.values()):
            self.assertTrue(appearance.isAncestorOf(control))
        for control in (d.topbar_layout, d.theme_state):
            self.assertTrue(desktop.isAncestorOf(control))
            self.assertFalse(appearance.isAncestorOf(control))
        me = d.navigation.categories[0]['sections']
        kde = d.navigation.categories[4]['sections'][0]['sections'][0]['sections']
        self.assertEqual((me[0]['title'], me[0]['page']), ('Sprache und Darstellung', d.appearance_page))
        self.assertEqual((kde[0]['title'], kde[0]['page']), ('Desktop-Design und Topbar', d.desktop_design_page))
        self.assertEqual(d.page_info[d.desktop_design_page]['title'], 'Desktop-Design und Topbar')
        d.show()
        d.navigation.show_group(d.kde_group)
        self.choose('Aussehen'); self.choose('Desktop-Design und Topbar')
        self.assertEqual(d.stack.currentIndex(), d.desktop_design_page)
        self.assertIn('Aussehen', d.navigation.back.text())

    def test_compose_has_its_own_direct_way_besides_the_apps_list(self):
        from settings_destinations import matching_pages, requested_page
        d = self.dialog
        self.assertEqual(requested_page(d, ['--compose']), d.app_pages['translate'])
        for query in ('Compose', 'Schreibstil', 'translate'):
            self.assertEqual(matching_pages(query)[0][1], '--compose', query)
        d.show()
        d.open_destination(['--compose'])
        self.assertEqual(d.page_info[d.stack.currentIndex()]['title'], 'Lumen Compose')
        d.navigation.show_category(1)
        self.choose('Lumen Compose')
        self.assertEqual(d.stack.currentIndex(), d.app_pages['translate'])
        self.assertIn('Lumen', d.navigation.back.text())
        d.nav_search.setText('Zielsprache'); d.navigation.activate_first()
        self.assertEqual(d.stack.currentIndex(), d.app_pages['translate'])

    def test_rows_and_buttons_stand_as_in_panorama(self):
        d = self.dialog
        page = next(i for i, info in enumerate(d.page_info) if info and info['title'] == 'Vorgaben für Gespräche')
        d.show(); d.open_page(page)
        for width, expected in ((900, Qt.AlignRight | Qt.AlignVCenter), (390, Qt.AlignmentFlag(0))):
            d.resize(width, 720); self.app.processEvents(); self.app.processEvents()
            form = d.stack.widget(page).findChildren(QFormLayout)[0]
            items = [form.itemAt(row, QFormLayout.FieldRole) for row in range(form.rowCount())]
            choices = [item for item in items if item and isinstance(item.widget(), QComboBox)]
            self.assertTrue(choices)
            self.assertEqual({item.alignment() for item in choices}, {expected}, width)
        # A choice at the right end shows an entry that only arrived after the page was first seen.
        d.resize(900, 720); d.open_page(page); self.app.processEvents()
        choice = d.stack.widget(page).findChildren(QFormLayout)[0]
        choice = next(item.widget() for row in range(choice.rowCount())
                      if (item := choice.itemAt(row, QFormLayout.FieldRole)) and isinstance(item.widget(), QComboBox))
        late = 'Ein langer Eintrag, der erst später dazukommt'
        choice.addItem(late); choice.setCurrentText(late); self.app.processEvents()
        self.assertGreater(choice.width(), choice.fontMetrics().horizontalAdvance(late))
        voice = next(i for i, info in enumerate(d.page_info) if info and info['title'] == 'Stimme & Vorlesen')
        d.open_page(voice); d.resize(900, 720); self.app.processEvents()
        speaker = d.stack.widget(voice).findChildren(QFormLayout)[0].itemAt(0, QFormLayout.FieldRole)
        self.assertEqual(speaker.alignment(), Qt.AlignmentFlag(0))  # long names keep the width of the row
        # A button in a column or alone in its row is only as wide as its words.
        for title in ('Lumen Compose', 'Modelle & Ressourcen'):
            index = next(i for i, info in enumerate(d.page_info) if info and info['title'] == title)
            d.open_page(index); d.resize(900, 720); self.app.processEvents()
            for button in d.stack.widget(index).findChildren(QPushButton):
                if button.isVisible():
                    self.assertLessEqual(button.width(), button.sizeHint().width(), button.text())

    def test_every_choice_at_the_right_end_really_stands_there(self):
        d = self.dialog; d.resize(900, 720); d.show()
        elsewhere, long_names = [], []
        for page in range(d.stack.count()):
            d.open_page(page); self.app.processEvents(); self.app.processEvents()
            for form in d.stack.widget(page).findChildren(QFormLayout):
                for row in range(form.rowCount()):
                    item = form.itemAt(row, QFormLayout.FieldRole)
                    control = item and item.widget()
                    if not control or not control.isVisible():
                        continue
                    if isinstance(control, QComboBox) and control.isEditable():
                        long_names.append(item.alignment())
                    if item.alignment() & Qt.AlignRight and control.geometry().right() != form.geometry().right():
                        elsewhere.append((d.page_info[page]['title'], type(control).__name__,
                                          control.geometry().right(), form.geometry().right()))
        self.assertEqual(elsewhere, [])
        self.assertTrue(long_names)  # a field one types into keeps the width of the row: a model's name is long
        self.assertEqual(set(long_names), {Qt.AlignmentFlag(0)})

    def test_the_rows_of_a_dialog_a_page_opened_are_left_alone(self):
        d = self.dialog; d.show()
        opened = QDialog(d.stack.widget(0)); self.addCleanup(opened.deleteLater)
        form = QFormLayout(opened); form.addRow('Name', QComboBox())
        before = form.rowWrapPolicy()
        d.resize(390, 780); self.app.processEvents()
        self.assertEqual((form.rowWrapPolicy(), form.itemAt(0, QFormLayout.FieldRole).alignment()),
                         (before, Qt.AlignmentFlag(0)))

    def test_a_question_looks_as_panorama_asks(self):
        box = desktop_design.question_box(self.dialog, 'Eintrag entfernen?', '„X“ austragen?', 'Entfernen', danger=True)
        self.addCleanup(box.deleteLater)
        self.assertEqual((box.objectName(), box.icon()), ('panoramaQuestion', QMessageBox.NoIcon))
        self.assertEqual((box.text(), box.informativeText()), ('Eintrag entfernen?', '„X“ austragen?'))
        action = box.button(QMessageBox.Yes)
        self.assertEqual((action.text(), action.objectName()), ('Entfernen', 'danger'))
        self.assertEqual(box.defaultButton(), box.button(QMessageBox.Cancel))
        self.assertIsNone(box.button(QMessageBox.Discard))
        # The names reach the stylesheet: the warning colour for a removal, the accent for the action.
        apply_design(self.app, 'graphite'); self.addCleanup(apply_design, self.app, 'system')
        removing = desktop_design.question_box(self.dialog, 'H?', 't', 'Entfernen', danger=True)
        saving = desktop_design.question_box(self.dialog, 'H?', 't', 'Speichern')
        for question in (removing, saving):
            self.addCleanup(question.deleteLater)
            question.show(); self.app.processEvents(); question.hide()
        colour = lambda question, role: question.button(QMessageBox.Yes).palette().color(role).name()
        self.assertEqual(colour(removing, QPalette.ButtonText), '#ffb9b4')
        self.assertEqual(colour(saving, QPalette.ButtonText), self.app.palette().color(QPalette.HighlightedText).name())

    def test_every_page_shows_every_text_at_390px_in_every_theme_and_language(self):
        from appearance import DEFAULT_DESIGN, apply_design
        self.addCleanup(apply_design, self.app, DEFAULT_DESIGN)
        for language in ('de', 'en'):
            with patch('lumen_i18n.language', return_value=language):
                d = SettingsDialog(assistant_settings=self.settings, files_settings=self.files, load_system=False)
                self.addCleanup(d.deleteLater)
                for theme in PANORAMA_THEMES:
                    apply_design(self.app, theme)
                    d.resize(390, 780); d.show(); self.app.processEvents()
                    for page in range(d.stack.count()):
                        with self.subTest(language=language, theme=theme, page=d.page_info[page]['title']):
                            d.open_page(page)
                            scroll = d.stack.currentWidget()
                            self.assertEqual(laid_out(scroll), [])
                            for tabs in scroll.widget().findChildren(QTabWidget):
                                for tab in range(1, tabs.count()):
                                    tabs.setCurrentIndex(tab)
                                    self.assertEqual(laid_out(scroll), [], tabs.tabText(tab))
                                tabs.setCurrentIndex(0)
                            self.assertEqual(d.width(), 390)
                    for category in range(len(d.navigation.categories)):
                        with self.subTest(language=language, theme=theme, category=category):
                            d.navigation.show_category(category)
                            self.assertEqual(laid_out(d.navigation.content.currentWidget()), [])
                with patch.object(desktop_design, 'ask', return_value=QMessageBox.StandardButton.Discard):
                    d.close()

    def test_the_persona_editor_of_a_connected_desktop_fits_390px(self):
        connection = dict(server='https://lumen.example:9443', device_id='aaaaaaaa-1111-2222-3333-444444444444')
        for language in ('de', 'en'):
            with self.subTest(language=language), patch('lumen_i18n.language', return_value=language), \
                    patch('lumen_connect.read_config', return_value=connection):
                d = SettingsDialog(assistant_settings=self.settings, files_settings=self.files, load_system=False)
                self.addCleanup(d.deleteLater); self.addCleanup(d.close)
                d.resize(390, 780); d.show(); d.open_page(d.persona_page)
                deadline = time.monotonic() + 60
                while d.persona_editor.editor is None:
                    self.assertLess(time.monotonic(), deadline, d.persona_editor.status.text())
                    QTest.qWait(20)
                editor = d.persona_editor.editor
                editor.local_panel.show()  # as with a persona of its own; the stored choice stays
                for toggle in editor.findChildren(QPushButton):
                    if toggle.isCheckable(): toggle.setChecked(True)
                self.assertEqual(laid_out(d.stack.currentWidget()), [])
                # Loaded later, its rows are laid out like those of every other page, narrow and wide.
                choices = [item for form in editor.findChildren(QFormLayout) for row in range(form.rowCount())
                           if (item := form.itemAt(row, QFormLayout.FieldRole)) and isinstance(item.widget(), QComboBox)]
                self.assertTrue(choices)
                self.assertEqual({item.alignment() for item in choices}, {Qt.AlignmentFlag(0)})
                d.resize(1120, 820); self.app.processEvents()
                self.assertIn(Qt.AlignRight | Qt.AlignVCenter, {item.alignment() for item in choices})

    def test_a_page_seen_wide_is_laid_out_anew_after_the_window_got_narrow_elsewhere(self):
        d = self.dialog
        d.resize(1120, 820); d.show(); self.app.processEvents()
        d.open_page(d.appearance_page); self.assertEqual(laid_out(d.stack.currentWidget()), [])
        d.navigation.show_category(1); d.hide()
        d.resize(390, 780); d.show(); self.app.processEvents()
        d.open_page(d.appearance_page)
        self.assertEqual(laid_out(d.stack.currentWidget()), [])

    def test_english_notification_and_nested_search(self):
        with patch('lumen_i18n.language', return_value='en'):
            d = SettingsDialog(assistant_settings=self.settings, files_settings=self.files, load_system=False)
            self.addCleanup(d.deleteLater)
            self.addCleanup(d.close)
            d.resize(390, 780)
            d.show()
            d.open_destination(['--notifications'])
            QTest.qWait(30)
            self.assertEqual(d.stack.currentWidget().horizontalScrollBar().maximum(), 0)
            self.assertEqual(d.nav.currentItem().text(), 'Me')
            self.assertEqual(d.page_info[d.stack.currentIndex()]['title'], 'Notifications and quiet hours')
            d.nav_search.setText('KDE and Plasma')
            d.navigation.activate_first()
            self.assertEqual(d.navigation.view[0], 'branch')
            d.nav_search.setText('Tastatur')
            d.navigation.activate_first()
            self.assertEqual(d.stack.currentIndex(), d.keyboard_page)
            self.assertIn('Input', d.navigation.back.text())

    def test_kde_subgroups_back_and_direct_entry(self):
        d = self.dialog
        d.resize(390, 780)
        d.show()
        n = d.navigation
        n.show_category(4)
        self.choose('KDE und Plasma')
        self.choose('Eingabe')
        self.choose('Tastatur')
        self.assertEqual(d.stack.currentIndex(), d.keyboard_page)
        n.go_back()
        self.choose('Mauszeiger')
        self.assertEqual(d.stack.currentIndex(), d.cursor_page)
        n.go_back()
        n.go_back()
        self.choose('Programme')
        self.choose('Standardprogramme')
        self.assertEqual(d.stack.currentIndex(), d.default_apps_page)
        d.open_destination(['--icons'])
        n.go_back()
        self.choose('Systemfarben')
        self.assertEqual(d.stack.currentIndex(), d.colors_page)
        self.assertEqual(self.settings.allKeys(), [])

    def test_settings_search_links_fields_and_memory_once(self):
        d = self.dialog
        d.show()
        n = d.navigation
        for term, target in [('Werkzeugfreigaben', d.auto), ('Dateisuche', d.delay),
                             ('Orte und Server', d.places)]:
            n.search.setText(term)
            n.activate_first()
            QTest.qWait(20)
            self.assertTrue(target.hasFocus(), term)
        for term, index in [('Persona', d.persona_page), ('Erscheinungsbild', 3),
                            ('Troubleshooter', d.troubleshooter_page), ('Keyboard', d.keyboard_page)]:
            n.search.setText(term)
            n.activate_first()
            self.assertEqual(d.stack.currentIndex(), index, term)
        with patch('lumen_apps.launch') as launch:
            n.search.setText('Lumen-Gedächtnis')
            launch.assert_not_called()
            n.activate_first()
            launch.assert_called_once_with('wissen', area='lumen')
        n.search.setText('Backup')
        self.assertTrue(n.results.item(0).text().startswith('Gerätesicherungen'))
        n.search.setText('Dieser Desktop')
        self.assertEqual(n.results.count(), 4)

    def test_help_includes_all_intermediate_steps(self):
        from settings_navigation import help_paths
        paths = help_paths()
        self.assertEqual(paths['models'], ['Einstellungen', 'Lumen', 'KI und Modelle', 'Modelle & Ressourcen'])
        self.assertEqual(paths['model_provider_access'], ['Einstellungen', 'Dieser Desktop', 'Wartung',
                                                        'Einrichtung', 'Einrichtungsassistent öffnen'])
        self.assertEqual(paths['local_memory'], ['Einstellungen', 'Lumen', 'Gedächtnis und Lernen'])
        self.assertEqual(paths['troubleshooting'], ['Einstellungen', 'Ich', 'Hilfe und Diagnose'])

    def test_local_and_browser_routes_are_separate(self):
        d = self.dialog
        d.show()
        n = d.navigation
        with patch('lumen_connect_gui.client.read_config', return_value={'server': 'https://demo.invalid:9443'}), \
                patch('PySide6.QtGui.QDesktopServices.openUrl', return_value=True) as browser:
            n.show_category(1)
            self.choose('KI und Modelle')
            browser.assert_not_called()
            for name, section in [('Servermodelle', 'provider'), ('Tokenverbrauch', 'provider#tokenverbrauch')]:
                self.choose(name)
                self.assertEqual(browser.call_args.args[0].toString(),
                                 'https://demo.invalid:9443/?app=settings&section=' + section)
            self.choose('Werkzeugfreigaben')
            QTest.qWait(10)
            self.assertTrue(d.auto.hasFocus())
            self.assertFalse(d.auto.isChecked())
            self.assertEqual(browser.call_count, 2)

    def test_system_category_entry_launches_app_on_first_click(self):
        d = self.dialog; d.show(); QTest.qWait(30)
        with patch('lumen_apps.QProcess.startDetached', return_value=(True, 42)) as launch:
            # Programmatic settings navigation must not launch another app.
            d.open_page(d.hardware_page); launch.assert_not_called()
            d.navigation.show_category(4); self.app.processEvents()
            self.choose('Apps auf diesem Desktop')
            self.app.processEvents()
            entry = next(b for b in d.navigation.overview.findChildren(QPushButton)
                         if b.isVisible() and b.accessibleName().startswith('Lumen System.'))
            QTest.mouseClick(entry, Qt.LeftButton)
            self.assertTrue(launch.call_args, 'The first click must start Lumen System')
            self.assertTrue(launch.call_args.args[0].endswith('lumen-system'))
            self.assertEqual(d.stack.currentIndex(), d.hardware_page)

    def test_system_search_launches_but_policy_target_only_opens_settings(self):
        d = self.dialog
        with patch('lumen_apps.QProcess.startDetached', return_value=(True, 42)) as launch:
            d.navigation.search.setText('Lumen System')
            d.navigation.activate_first()
            self.assertEqual(launch.call_count, 1)
            launch.reset_mock()
            d.navigation.activate_page(d.hardware_page, d.stack.widget(d.hardware_page))
            launch.assert_not_called()
        with patch('lumen_apps.launch', side_effect=OSError('Launch unavailable')):
            d.open_system(); self.assertEqual(d.status.text(), 'Launch unavailable')

    def test_section_rows_have_readable_labels_after_category_switch(self):
        from PySide6.QtWidgets import QLabel
        d = self.dialog; d.show(); QTest.qWait(20)
        for index in (1, 3, 0):
            d.nav.setCurrentRow(index); self.app.processEvents()
            entries = [b for b in d.navigation.overview.findChildren(QPushButton) if b.isVisible()]
            self.assertTrue(entries)
            for entry in entries:
                self.assertGreaterEqual(entry.height(), 72)
                for caption in entry.findChildren(QLabel):
                    self.assertGreater(caption.height(), 0)

    def test_overview_and_details_share_the_panorama_content_edge(self):
        from PySide6.QtCore import QPoint
        from PySide6.QtWidgets import QLabel
        from desktop_design import NAV_WIDTH
        d = self.dialog; d.resize(960, 640); d.show(); QTest.qWait(30)
        d.navigation.show_category(0); self.app.processEvents()
        overview_title = next(label for label in d.navigation.overview.findChildren(QLabel)
                              if label.text() == d.navigation.categories[0]['title'])
        overview_x = overview_title.mapTo(d, QPoint()).x()
        page = next(index for index in range(d.stack.count())
                    if d.apply_appearance in d.stack.widget(index).findChildren(QPushButton))
        d.open_page(page); self.app.processEvents()
        detail_title = next(label for label in d.stack.widget(page).findChildren(QLabel)
                            if label.text() == d.page_info[page]['title'])
        self.assertEqual(detail_title.mapTo(d, QPoint()).x(), overview_x)
        self.assertEqual(d.navigation.nav.width(), NAV_WIDTH)
        title = next(label for label in d.navigation.findChildren(QLabel)
                     if label.objectName() == 'desktopAppTitle')
        self.assertEqual(title.font().pixelSize(), 26)

    def test_compact_design_action_scrolls_into_view_and_works_from_keyboard(self):
        from PySide6.QtCore import QPoint, QPointF
        from PySide6.QtGui import QWheelEvent
        d = self.dialog; d.resize(960, 640); d.show(); QTest.qWait(30)
        page = next(index for index in range(d.stack.count())
                    if d.apply_appearance in d.stack.widget(index).findChildren(QPushButton))
        d.open_page(page); self.app.processEvents()
        scroll = d.stack.widget(page); viewport = scroll.viewport()
        point = viewport.rect().center()
        for _ in range(10):  # The wheel brings the end of the page into view.
            wheel = QWheelEvent(QPointF(point), QPointF(viewport.mapToGlobal(point)),
                                QPoint(), QPoint(0, -360), Qt.NoButton, Qt.NoModifier,
                                Qt.NoScrollPhase, False)
            QApplication.sendEvent(viewport, wheel); self.app.processEvents()
        bounds = d.apply_appearance.rect().translated(d.apply_appearance.mapTo(viewport, QPoint()))
        self.assertTrue(viewport.rect().contains(bounds), bounds)
        d.apply_appearance.setFocus(Qt.TabFocusReason)
        with patch.object(d, 'perform') as perform:
            QTest.keyClick(d.apply_appearance, Qt.Key_Space)
            self.assertEqual(perform.call_args.args[0], 'appearance')

    def test_wizard_changes_refresh_shared_voice_fields_without_reverting_them(self):
        from PySide6.QtWidgets import QFormLayout
        d = self.dialog
        def wizard(*args, **kwargs):
            self.settings.setValue('speechEngine', 'qwen'); self.settings.setValue('speechSpeaker', 'Aiden')
            self.settings.setValue('speechLanguage', 'en'); self.settings.setValue('speechVocabulary', 'New term')
        with patch('setup_dialog.open_setup', side_effect=wizard): d.open_setup_wizard(2)
        self.assertEqual(d.voice_form.itemAt(0, QFormLayout.FieldRole).widget().currentData(), 'qwen')
        self.assertEqual(d.voice_form.itemAt(1, QFormLayout.FieldRole).widget().currentText(), 'Aiden')
        self.assertEqual(d.recognition_form.itemAt(0, QFormLayout.FieldRole).widget().currentData(), 'en')
        self.assertEqual(d.recognition_form.itemAt(1, QFormLayout.FieldRole).widget().text(), 'New term')

    def test_five_categories_cover_every_old_page_and_new_speech_pages(self):
        d = self.dialog
        self.assertEqual([c['title'] for c in d.navigation.categories],
                         ['Ich', 'Lumen', 'Verbindungen und Geräte', 'Daten und Sicherung', 'Dieser Desktop'])
        self.assertEqual([s['title'] for s in d.navigation.categories[2]['sections']],
                         ['Serververbindung', 'Lokaler Datenabgleich', 'Online-Konten', 'Geräte', 'Dienstzugänge'])
        def pages(rows):
            for row in rows:
                if 'sections' in row:
                    yield from pages(row['sections'])
                else:
                    yield row['page']
        represented = set(pages(d.navigation.categories))
        self.assertEqual(represented,set(range(d.stack.count())))
        self.assertEqual(d.navigation.content.currentIndex(),0)
        self.assertEqual(self.settings.allKeys(),[]); self.assertEqual(self.files.allKeys(),[])
        for index in range(d.stack.count()):
            d.open_page(index); self.assertEqual(d.stack.currentIndex(),index)
            self.assertEqual(d.navigation.content.currentIndex(),1)
        for key,index in d.app_pages.items():
            d.open_page(index); self.assertEqual(d.stack.currentIndex(),index,key)

    def test_setting_search_opens_hidden_control_and_preserves_unsaved_values(self):
        d = self.dialog; d.show(); self.app.processEvents()
        d.delay.setValue(700); d.delay.editingFinished.emit()  # written on leaving the field
        selected_design = d.appearance.checkedButton()
        d.open_page(3); d.theme_buttons['midnight'].setFocus()
        d.nav_search.setFocus(); d.nav_search.setText('Tipp-Pause')
        self.assertGreater(d.navigation.results.count(),0)
        QTest.keyClick(d.nav_search, Qt.Key_Return); QTest.qWait(10)
        self.assertEqual(d.stack.currentIndex(),1)
        self.assertTrue(d.delay.isVisible()); self.assertEqual(d.delay.value(),700)
        self.assertIs(d.appearance.checkedButton(), selected_design)
        self.assertEqual(self.files.allKeys(),['searchDelay'])
        d.nav_search.setText('Stimme')
        self.assertTrue(any(page==d.speech_output_page for page,target,category in d.navigation.hits))
        d.nav_search.setText('this-does-not-exist')
        self.assertFalse(d.navigation.empty.isHidden())
        self.assertEqual(d.navigation.results.count(),0)
        d.nav_search.clear(); self.assertEqual(d.stack.currentIndex(),1)
        self.assertEqual(self.settings.allKeys(),[])

    def test_search_does_not_index_personal_values_or_trigger_system_actions(self):
        d = self.dialog; d.workdir.setText('/private-unique-folder')
        d.perform = lambda *args: self.fail('Navigation must not perform system writes')
        d.nav_search.setText('private-unique-folder'); self.assertEqual(d.navigation.results.count(),0)
        d.nav_search.setText('Fensterdekoration')
        hit = next((i for i,(page,target,category) in enumerate(d.navigation.hits) if target and isinstance(target,QPushButton) and 'Fensterdekoration' in target.text()),None)
        self.assertIsNotNone(hit)
        d.show(); d.navigation.activate_result(d.navigation.results.item(hit)); QTest.qWait(10)
        self.assertEqual(d.stack.currentIndex(),d.desktop_design_page)
        self.assertTrue(d.navigation.hits[hit][1].isVisible())
        self.assertEqual(self.settings.allKeys(),[])

    def test_network_removal_search_opens_the_page_without_selecting_or_removing_a_profile(self):
        from lumen_i18n import tr
        dialog = self.dialog
        profiles = dialog.network_profiles
        with patch.object(profiles.worker, 'run') as run:
            dialog.show()
            dialog.nav_search.setText(tr('Profil entfernen …'))
            self.assertIs(dialog.navigation.hits[0][1], profiles.remove_button)
            dialog.navigation.activate_first()
            self.app.processEvents()
            self.assertEqual(dialog.stack.currentIndex(), dialog.network_profiles_page)
            self.assertIsNone(profiles.editor)
            self.assertTrue(run.called)
            self.assertTrue(all(call.args[0] == ['--list'] for call in run.call_args_list))

    def test_category_switch_keeps_drafts_and_back_returns_to_overview(self):
        d = self.dialog; d.open_page(1); d.hidden.setChecked(True)
        d.nav.setCurrentRow(4); self.assertEqual(d.navigation.content.currentIndex(),0)
        d.open_page(1); self.assertTrue(d.hidden.isChecked())
        d.navigation.back.click(); self.assertEqual(d.navigation.content.currentIndex(),0)
        self.assertEqual(self.files.allKeys(),[])

    def test_troubleshooter_is_in_me_and_routes_repairs_without_changing_settings(self):
        d = self.dialog; d.show(); d.nav.setCurrentRow(0); self.app.processEvents()
        entry = next(b for b in d.navigation.overview.findChildren(QPushButton)
                     if b.isVisible() and b.accessibleName().startswith('Hilfe und Diagnose.'))
        QTest.mouseClick(entry, Qt.LeftButton)
        self.assertEqual(d.stack.currentIndex(), d.troubleshooter_page)
        self.assertIsNone(d.troubleshooter.job)
        d.troubleshooter.show_report(dict(checked_at='2026-10-05T12:00:00+00:00', checks=[
            dict(title='Engine', state='warning', message='Needs setup', action='model')]))
        self.assertTrue(d.troubleshooter.copy.isEnabled())
        with patch.object(d, 'open_setup_wizard') as wizard:
            action = d.troubleshooter.results.itemAt(0).widget().findChild(QPushButton)
            QTest.mouseClick(action, Qt.LeftButton); wizard.assert_called_once_with(1)
        d.troubleshooter.copy.click(); self.assertIn('Needs setup', self.app.clipboard().text())
        self.app.clipboard().clear()
        self.assertEqual(self.settings.allKeys(), []); self.assertEqual(self.files.allKeys(), [])

    def test_troubleshooter_worker_finishes_and_can_be_cancelled(self):
        from lumen_service import engine_info
        from PySide6.QtCore import QProcess
        ENGINE_VERSION = engine_info()['version']
        tool = Path(self.tmp.name)/'opencode'
        tool.write_text('#!/bin/sh\nprintf "%s\\n" "' + ENGINE_VERSION + '"\n'); tool.chmod(0o700)
        t = self.dialog.troubleshooter
        with patch.dict(os.environ, LUMEN_OPENCODE_BIN=str(tool), PATH=self.tmp.name):
            t.run()
            self.assertFalse(t.start.isEnabled())
            for _ in range(100):
                if t.job is None: break
                QTest.qWait(30)
            self.assertIsNone(t.job); self.assertTrue(t.copy.isEnabled(), t.status.text())
            self.assertEqual(t.results.count(), 7); self.assertTrue(t.start.isEnabled())
            t.run(); job = t.job; t.stop()
            self.assertIsNone(t.job); self.assertEqual(job.state(), QProcess.NotRunning)
            self.assertTrue(t.start.isEnabled()); self.assertFalse(t.copy.isEnabled())


if __name__ == '__main__': unittest.main()
