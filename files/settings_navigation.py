"""Settings groups, direct setting search and expandable technical details."""
from PySide6.QtCore import QEvent, Qt, QTimer
from PySide6.QtGui import QKeySequence, QShortcut
from PySide6.QtWidgets import (QWidget, QVBoxLayout, QHBoxLayout, QLabel, QLineEdit,
    QListWidget, QListWidgetItem, QPushButton, QScrollArea, QStackedWidget, QFormLayout,
    QAbstractButton, QComboBox)
from lumen_i18n import catalog, tr
from lumen_qt import is_deleted
from desktop_design import NAV_WIDTH, PAGE_SPACING


def label(value, style=''):
    item = QLabel(value); item.setWordWrap(True); item.setTextFormat(Qt.PlainText)
    if style: item.setObjectName(style)
    return item


class Details(QWidget):
    def __init__(self, title, parent=None):
        super().__init__(parent)
        root = QVBoxLayout(self); root.setContentsMargins(0, 0, 0, 0)
        self.toggle = QPushButton(title); self.toggle.setAutoDefault(False); self.toggle.setCheckable(True); self.toggle.setObjectName('quiet')
        self.body = QWidget(); self.body.settings_toggle = self.toggle
        self.content = QVBoxLayout(self.body); self.content.setContentsMargins(0, 8, 0, 0)
        self.body.hide(); self.toggle.toggled.connect(self.body.setVisible)
        self.toggle.setAccessibleName(title)
        def caption(opened): self.toggle.setText(('⌄  ' if opened else '›  ') + title.replace('&', '&&'))
        self.toggle.toggled.connect(caption); caption(False)
        root.addWidget(self.toggle, 0, Qt.AlignLeft); root.addWidget(self.body)


class SectionButton(QPushButton):
    """Let both lines wrap inside the scroll area, including at desktop zoom."""
    def __init__(self, title, description, *, compact=False):
        super().__init__()
        self.setAutoDefault(False)
        self.setObjectName('connectionRow' if compact else 'settingsSection')
        self.row_height = 64 if compact else 72
        self.settings_title = title
        self.setAccessibleName(title + '. ' + description)
        row = QHBoxLayout(self)
        row.setContentsMargins(12, 10, 12, 10)
        copy = QVBoxLayout()
        copy.setSpacing(4)
        self.lines = (label(title, 'settingsSectionTitle'), label(description.removesuffix(' ↗'), 'settingsDescription'))
        for child in self.lines:
            child.setAttribute(Qt.WA_TransparentForMouseEvents)
            copy.addWidget(child)
        row.addLayout(copy, 1)
        self.arrow = label('↗' if description.endswith(' ↗') else '›')
        self.arrow.setAttribute(Qt.WA_TransparentForMouseEvents)
        row.addWidget(self.arrow)

    def fit(self):
        # The box layout underestimates wrapped lines: add up what the two lines need at the text width.
        row = self.layout(); margins = row.contentsMargins()
        width = self.width() - margins.left() - margins.right() - row.spacing() - self.arrow.sizeHint().width()
        needed = margins.top() + margins.bottom() + row.itemAt(0).layout().spacing() + sum(line.heightForWidth(width) for line in self.lines)
        self.setMinimumHeight(max(self.row_height, needed))
        row.invalidate()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self.fit()

    def event(self, event):
        # A new style or font (a theme switched while the page is open) changes how many lines fit.
        result = super().event(event)
        if event.type() in (QEvent.Polish, QEvent.Show, QEvent.FontChange, QEvent.StyleChange):
            QTimer.singleShot(0, self, self.fit)
        return result


class SettingsNavigation(QWidget):
    def __init__(self, stack, pages, categories, parent):
        super().__init__(parent)
        self.stack = stack; self.pages = pages; self.categories = categories
        self.branches = {}
        self.owners = {}
        def register(group, path):
            self.branches[path] = group
            for index, row in enumerate(group['sections']):
                if 'sections' in row:
                    register(row, path + (index,))
                elif row.get('target') is None:
                    self.owners.setdefault(row['page'], path)
        for index, group in enumerate(categories):
            register(group, (index,))
        self.field_links = [(1, tr('Dateisuche'), parent.delay), (1, tr('Orte und Server'), parent.places)]
        self.translations = {value: key for key, value in catalog().items()}
        self.hits = []
        root = QVBoxLayout(self); root.setContentsMargins(0, 0, 0, 0); root.setSpacing(PAGE_SPACING)
        header = QHBoxLayout(); header.setSpacing(PAGE_SPACING)
        title = label(tr('Einstellungen'), 'desktopAppTitle'); title.setMinimumWidth(NAV_WIDTH)
        self.title = title
        header.addWidget(title)
        self.groups = QComboBox()
        self.groups.setAccessibleName(tr('Einstellungsbereiche'))
        self.groups.addItems([group['title'] for group in categories])
        self.groups.hide()
        root.addWidget(self.groups)
        self.groups.activated.connect(self.show_category)
        self.search = QLineEdit(); self.search.setPlaceholderText(tr('Eine Einstellung suchen …'))
        self.search.setAccessibleName(tr('Alle Einstellungen durchsuchen')); self.search.setClearButtonEnabled(True)
        header.addWidget(self.search, 1); root.addLayout(header)
        body = QHBoxLayout(); body.setSpacing(PAGE_SPACING); root.addLayout(body, 1)
        self.nav = QListWidget(); self.nav.setObjectName('settingsNavigation')
        self.nav.setWordWrap(True)
        self.nav.setAccessibleName(tr('Einstellungsbereiche')); self.nav.setFixedWidth(NAV_WIDTH); self.nav.setSpacing(6)
        for category in categories: self.nav.addItem(category['title'])
        body.addWidget(self.nav)
        self.content = QStackedWidget(); body.addWidget(self.content, 1)
        overview = QScrollArea(); overview.setWidgetResizable(True); overview.setFrameShape(QScrollArea.NoFrame)
        self.overview = QWidget(); self.overview_layout = QVBoxLayout(self.overview)
        self.overview_layout.setContentsMargins(0, 4, 0, 4); self.overview_layout.setSpacing(10)
        overview.setObjectName('settingsSheet'); self.overview.setObjectName('settingsSheetBody')
        overview.setWidget(self.overview); self.content.addWidget(overview)
        detail = QWidget(); detail_layout = QVBoxLayout(detail); detail_layout.setContentsMargins(0, 0, 0, 0)
        self.back = QPushButton(); self.back.setAutoDefault(False); self.back.setObjectName('quiet'); self.back.clicked.connect(self.go_back)
        detail_layout.addWidget(self.back, 0, Qt.AlignLeft); detail_layout.addWidget(stack, 1)
        self.content.addWidget(detail)
        results = QWidget(); results_layout = QVBoxLayout(results); results_layout.setContentsMargins(0, 4, 0, 4)
        self.result_title = label(tr('Suchergebnisse'), 'settingsTitle'); results_layout.addWidget(self.result_title)
        self.results = QListWidget(); self.results.setObjectName('settingsResults')
        self.results.setAccessibleName(tr('Gefundene Einstellungen')); results_layout.addWidget(self.results)
        self.empty = label(tr('Keine passende Einstellung. Versuche zum Beispiel „Stimme“, „Vorschau“ oder „Tastenkürzel“.'))
        results_layout.addWidget(self.empty); self.content.addWidget(results)
        self.nav.itemClicked.connect(self.select_current_category)
        self.nav.currentRowChanged.connect(self.show_category)
        self.search.textChanged.connect(self.filter)
        self.search.returnPressed.connect(self.activate_first)
        self.results.itemClicked.connect(self.activate_result)
        self.results.itemActivated.connect(self.activate_result)
        shortcut = QShortcut(QKeySequence.Find, self); shortcut.activated.connect(self.focus_search)
        self.results.setWordWrap(True)
        self.results.setTextElideMode(Qt.ElideNone)
        self.results.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.escape = QShortcut(QKeySequence(Qt.Key_Escape), self)
        self.escape.activated.connect(self.search.clear)
        self.escape.setEnabled(False)
        self.nav.setCurrentRow(0)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        narrow = self.width() < 710
        self.nav.setVisible(not narrow)
        self.title.setVisible(not narrow)
        self.groups.setVisible(narrow)
        self.results.setSpacing(2 if narrow else 0)

    def select_group(self, index):
        self.nav.blockSignals(True); self.nav.setCurrentRow(index); self.nav.blockSignals(False)
        self.groups.setCurrentIndex(index)

    def focus_search(self):
        self.search.setFocus(); self.search.selectAll()

    def clear_search(self):
        self.escape.setEnabled(False)
        self.search.blockSignals(True); self.search.clear(); self.search.blockSignals(False)

    def select_current_category(self, item):
        if self.view[0] != 'category' or self.search.text():
            self.show_category(self.nav.row(item))

    def show_category(self, index):
        if index >= 0:
            self.show_branch((index,))

    def show_group(self, group):
        self.show_branch(next(path for path, node in self.branches.items() if node is group))

    def show_branch(self, path):
        self.select_group(path[0])
        self.clear_search()
        self.path = path
        self.view = ('category', path[0]) if len(path) == 1 else ('branch', path)
        group = self.branches[path]
        while self.overview_layout.count():
            item = self.overview_layout.takeAt(0)
            if item.widget():
                item.widget().hide(); item.widget().deleteLater()
        if len(path) > 1:
            up = QPushButton(self.back_caption(path[:-1]))
            up.setObjectName('quiet')
            up.setAutoDefault(False)
            up.clicked.connect(self.go_back)
            self.overview_layout.addWidget(up, 0, Qt.AlignLeft)
        heading = label(group['title'], 'settingsTitle')
        heading.setFocusPolicy(Qt.StrongFocus)
        self.overview_layout.addWidget(heading)
        self.overview_layout.addWidget(label(group['description'], 'settingsSubtitle'))
        self.overview_layout.addSpacing(8)
        for index, section in enumerate(group['sections']):
            entry = SectionButton(section['title'], section['description'])
            entry.clicked.connect(lambda _=False, i=index: self.choose(i))
            self.overview_layout.addWidget(entry)
        self.overview_layout.addStretch()
        self.content.setCurrentIndex(0)
        self.content.currentWidget().verticalScrollBar().setValue(0)
        if not self.nav.hasFocus():
            heading.setFocus(Qt.OtherFocusReason)

    def back_caption(self, path):
        return '‹  ' + self.branches[path]['title'].replace('&', '&&')

    def choose(self, index):
        row = self.branches[self.path]['sections'][index]
        if 'sections' in row:
            self.show_branch(self.path + (index,))
        else:
            self.activate_page(row['page'], row.get('target'), self.path)

    def activate_page(self, page, target=None, category=None):
        """User activation may open an app; restoring a settings page never does."""
        path = category or self.owners[page]
        if callable(target):
            if self.content.currentIndex() == 2:
                self.show_branch(path)
            target()
            return
        self.open_page(page, target, path)
        if isinstance(target, SectionButton) and not is_deleted(target):
            target.click()
        if target is None:
            for row in self.branches[path]['sections']:
                if row.get('page') == page and row.get('activate'):
                    row['activate']()
                    break

    def open_page(self, page, target=None, category=None):
        if not 0 <= page < self.stack.count(): return
        self.clear_search()
        self.path = category or self.owners[page]
        self.select_group(self.path[0])
        self.back.setText(self.back_caption(self.path))
        self.stack.setCurrentIndex(page); self.content.setCurrentIndex(1); self.view = ('page', page)
        # A page that was laid out while the window was wider keeps that width until its layout is redone.
        self.stack.currentWidget().widget().layout().invalidate()
        if target is None:
            self.back.setFocus(Qt.OtherFocusReason)
        if target is not None and is_deleted(target): target = None
        if target is not None:
            ancestor = target
            while ancestor is not None and ancestor is not self.stack:
                toggle = getattr(ancestor, 'settings_toggle', None)
                if toggle is not None: toggle.setChecked(True)
                ancestor = ancestor.parentWidget()
            def focus():
                if is_deleted(target): return
                self.stack.widget(page).ensureWidgetVisible(target, 24, 36)
                target.setFocus(Qt.OtherFocusReason)
            QTimer.singleShot(0, focus)

    def go_back(self):
        if self.view[0] == 'branch':
            self.show_branch(self.path[:-1])
        else:
            self.show_branch(self.path)

    def records(self):
        # Index authored labels, not values containing private paths, keys or model names.
        for page, info in enumerate(self.pages):
            category = self.owners[page]
            crumb = self.breadcrumb(category)
            if self.branches[category]['title'] != info['title']:
                crumb += '  ›  ' + info['title']
            yield info['title'], crumb, page, None, category
            widget = self.stack.widget(page).widget(); fields = {}
            for form in widget.findChildren(QFormLayout):
                for row in range(form.rowCount()):
                    caption = form.itemAt(row, QFormLayout.LabelRole); field = form.itemAt(row, QFormLayout.FieldRole)
                    if caption and isinstance(caption.widget(), QLabel) and field:
                        target = field.widget()
                        if target is None and field.layout():
                            target = next((field.layout().itemAt(i).widget() for i in range(field.layout().count()) if field.layout().itemAt(i).widget()), None)
                        fields[caption.widget()] = target
            seen = set()
            for child in widget.findChildren(QWidget):
                if isinstance(child, QLabel) and child not in fields: continue
                name = child.text() if isinstance(child, (QLabel, QAbstractButton)) else child.accessibleName()
                if isinstance(child, SectionButton):
                    name = child.settings_title
                name = ' '.join(name.replace('&', '').split())
                if not name or len(name) > 110 or name in seen: continue
                if isinstance(child, QAbstractButton) and any(word.casefold() in name.casefold() for word in (tr('Übernehmen'), tr('Speichern'))): continue
                seen.add(name)
                yield name, crumb, page, fields.get(child) or child, category
        yield from self.sections()
        for page, name, target in self.field_links:
            path = self.owners[page]
            yield name, self.breadcrumb(path) + '  ›  ' + self.pages[page]['title'], page, target, path

    def breadcrumb(self, path):
        return '  ›  '.join(self.branches[path[:i]]['title'] for i in range(1, len(path)+1))

    def sections(self, only=None):
        for path, group in self.branches.items():
            if only and path != only: continue
            for i, row in enumerate(group['sections']):
                target = row.get('target')
                if 'sections' in row:
                    target = lambda p=path+(i,): self.show_branch(p)
                yield row['title'], self.breadcrumb(path) + '  ›  ' + row['description'], row.get('page'), target, path

    def filter(self, query):
        words = query.replace('&', ' ').casefold().split()
        if not words:
            kind, value = self.view
            if kind == 'page': self.open_page(value, category=self.path)
            else: self.show_branch(self.path)
            return
        self.escape.setEnabled(True)
        self.results.clear(); self.hits = []; seen = set()
        from settings_destinations import DESTINATIONS
        aliases = {tr(title): (title + ' ' + terms).casefold()
                   for flag, page, title, terms in DESTINATIONS}
        aliases.update({
            tr('Gedächtnis und Lernen'): 'gedächtnis lumen-gedächtnis memory learning',
            tr('Gerätesicherungen'): 'backup backups sicherungen',
            tr('Dateien und Vorschau'): 'dateien vorschau navigation files preview',
            tr('Orte und Server'): 'orte server nas smb sftp webdav locations',
            tr('Vorgaben für Gespräche'): 'modell arbeitsweise model behavior',
            tr('Integrationen'): 'systemintegration system integration',
            tr('Desktop-Design und Topbar'): 'systemdesign topbar leiste widgets kde plasma',
            tr('KI und Modelle'): 'ki modelle ai models',
            tr('Fähigkeiten und Erweiterungen'): 'fähigkeiten erweiterungen capabilities extensions mcp',
        })
        def translated(name):
            return catalog().get(name, self.translations.get(name, '')).casefold()
        query = ' '.join(words)
        exact = next(((i,) for i, g in enumerate(self.categories)
                      if query in (g['title'].casefold(), translated(g['title']))), None)
        def rank(row):
            name, _, page, target, _ = row
            title = name.casefold()
            return (not isinstance(target, SectionButton) or not all(w in title for w in words),
                    query not in (title, translated(name)),
                    not all(w in title for w in words), not all(w in aliases.get(name, '') for w in words),
                    page is not None and target is not None)
        records = self.sections(exact) if exact else sorted(self.records(), key=rank)
        for name, crumb, page, target, category in records:
            terms = ' '.join((name.casefold(), translated(name), aliases.get(name, ''),
                              crumb.partition('  ›  ')[2].casefold()))
            if not exact and not all(word in terms for word in words): continue
            key = (page, ' '.join(name.replace('&', '').split()).casefold())
            if key in seen: continue
            seen.add(key); self.hits.append((page, target, category))
            item = QListWidgetItem(name+'\n'+crumb)
            item.setData(Qt.UserRole, len(self.hits)-1); self.results.addItem(item)
        self.result_title.setText(tr('Gefundene Einstellungen: {0}', len(self.hits)))
        self.empty.setVisible(not self.hits); self.results.setVisible(bool(self.hits))
        if self.hits: self.results.setCurrentRow(0)
        self.content.setCurrentIndex(2)

    def activate_first(self):
        if self.hits: self.activate_result(self.results.currentItem())

    def activate_result(self, item):
        if item is not None and self.content.currentIndex() == 2:
            self.activate_page(*self.hits[item.data(Qt.UserRole)])


def help_paths():
    settings = tr('Einstellungen')
    ai = [settings, 'Lumen']
    connections = [settings, tr('Verbindungen und Geräte')]
    server = connections + [tr('Serververbindung')]
    return {
        'persona': ai + [tr('Persönlichkeit')],
        'local_memory': ai + [tr('Gedächtnis und Lernen')],
        'models': ai + [tr('KI und Modelle'), tr('Modelle & Ressourcen')],
        'devices_and_pairing': server,
        'server_programs': server + [tr('Programme für Lumen')],
        'computer': server + [tr('Befehle auf diesem Rechner')],
        'local_sync': connections + [tr('Lokaler Datenabgleich')],
        'file_accounts': connections + [tr('Online-Konten')],
        'model_provider_access': ai + [tr('KI und Modelle'), tr('KI-Zugang'), tr('Auswahl übernehmen und testen')],
        'routines': [tr('Lumen Code & Automation'), tr('Routinen')],
        'troubleshooting': [settings, tr('Ich'), tr('Hilfe und Diagnose')],
    }


def categories(dialog):
    def section(page, title=None, description=None, target=None, activate=None):
        info = dialog.page_info[page]
        return dict(page=page, title=title or info['title'], description=description or info['subtitle'], target=target, activate=activate)
    from lumen_apps import catalogue
    from lumen_connect_gui import open_server_page

    def web(page):
        return lambda: open_server_page(page, dialog.status)

    def group(title, description, *rows):
        return dict(title=title, description=description, sections=rows)

    def memory():
        from lumen_apps import launch
        try:
            launch('wissen', area='lumen')
        except (OSError, ValueError) as error:
            dialog.status.setText(str(error))

    apps = [section(dialog.app_pages[key], title, description, activate=dialog.open_system if key == 'system' else None)
            for key, title, description, icon in catalogue(include_utilities=True) if key != 'search']
    dialog.sound_group = group(tr('Meldungen und Ton'), tr('Mitteilungen, Ereignistöne und Systemklänge'),
        section(dialog.notice_rules_page), section(dialog.event_sounds_page), section(dialog.sound_theme_page))
    dialog.kde_group = group(tr('KDE und Plasma'), tr('Leisten, Anzeige, Netzwerk, Eingabe und Ton'),
        group(tr('Aussehen'), tr('Design, Fenster, Symbole und Schriften'),
            section(dialog.desktop_design_page),
            section(dialog.colors_page), section(dialog.icons_page), section(dialog.plasma_style_page),
            section(dialog.effects_page), section(dialog.frames_page), section(dialog.window_rules_page),
            section(dialog.app_style_page), section(dialog.gtk_style_page), section(dialog.toolbars_page),
            section(dialog.fonts_page), section(dialog.smoothing_page)),
        section(4, description=tr('Position, Größe und Elemente deiner Panels')),
        section(dialog.wallpaper_page),
        group(tr('Eingabe'), tr('Tastatur, Kürzel, Maus und Touchpad'),
            section(dialog.shortcut_page_index), section(dialog.keyboard_page),
            section(dialog.keyboard_layouts_page), section(dialog.pointer_page), section(dialog.cursor_page)),
        group(tr('Bildschirme'), tr('Anzeige, Nachtlicht und Zeitpläne'),
            section(dialog.displays_page, tr('Anordnung und Skalierung')), section(dialog.night_light_page), section(dialog.day_night_page)),
        group(tr('Programme'), tr('Standardprogramme und Autostart'),
            section(dialog.default_apps_page), section(dialog.autostart_page)),
        dialog.sound_group,
        group(tr('Netzwerk und Bluetooth'), tr('Verbindungen, Hotspot, Proxy und Geräte'),
            section(dialog.network_profiles_page), section(dialog.hotspot_page),
            section(dialog.proxy_page), section(dialog.bluetooth_page), section(6)))

    return [
        group(tr('Ich'), tr('Sprache, Darstellung, Meldungen und Hilfe.'),
            section(dialog.appearance_page, description=tr('Sprache, Design, Schrift und Dichte auf diesem Desktop')),
            section(dialog.app_pages['notification'], description=tr('Popups und Spielruhe hier, Zustellung im Web')),
            section(dialog.troubleshooter_page, description=tr('Probleme auf diesem Rechner prüfen'))),
        group('Lumen', tr('Wie Lumen arbeitet, zuhört und spricht.'),
            section(dialog.persona_page, description=tr('Kontovorgabe oder eigene Einstellung für diesen Desktop')),
            section(dialog.app_pages['wissen'], tr('Gedächtnis und Lernen'),
                    tr('Erinnerungen, Lernen und lokaler Abgleich ↗'), memory),
            group(tr('KI und Modelle'), tr('Modell, Arbeitsweise, Werkzeugfreigaben und Ressourcen'),
                section(0, tr('KI-Zugang'), tr('Anbieter verbinden und testen'), dialog.ai.provider),
                section(0), section(dialog.models_page),
                section(0, tr('Werkzeugfreigaben'), tr('Befehle und Dateiänderungen erlauben'), dialog.auto),
                section(0, tr('Servermodelle'), tr('KI und Modelle im Browser öffnen ↗'), web('provider')),
                section(0, tr('Tokenverbrauch'), tr('Verbrauch im Browser öffnen ↗'), web('usage'))),
            group(tr('Spracheingabe und Stimme'), tr('Mikrofon, Diktat und Vorlesen'),
                section(dialog.speech_input_page), section(dialog.speech_output_page)),
            section(dialog.app_pages['translate'], description=tr('Zielsprache, Schreibstil und Startmodus für neue Texte')),
            section(9, description=tr('Lokale Werkzeuge und Verweis zum Server'), activate=dialog.extensions.refresh)),
        group(tr('Verbindungen und Geräte'), tr('Server, lokale Daten und verbundene Konten.'),
            section(dialog.server_page), section(dialog.sync_page), section(dialog.accounts_page),
            section(dialog.server_page, tr('Geräte'), tr('Gerätefreigaben im Browser öffnen ↗'), web('devices')),
            section(dialog.server_page, tr('Dienstzugänge'), tr('Eingetragene Programme im Browser verbinden ↗'), web('connections'))),
        group(tr('Daten und Sicherung'), tr('Dateien, Vorschauen und Sicherungsstände.'),
            section(1, description=tr('Startordner, Suche und Bibliotheken in Files')),
            section(dialog.server_page, tr('Gerätesicherungen'), tr('Sicherungen im Browser öffnen ↗'), web('backups'))),
        group(tr('Dieser Desktop'), tr('KDE, Plasma, Apps und Wartung.'),
            dialog.kde_group, section(dialog.app_pages['search'], description=tr('Quellen in Lumen und Link zu KRunner')),
            group(tr('Apps auf diesem Desktop'), tr('Fenster, Startverhalten und App-Einstellungen'), *apps),
            group(tr('Wartung'), tr('Einrichtung, Updates, Dienste und Stabilität'),
                section(8, description=tr('Anbieter verbinden und Erweiterungen installieren')),
                section(dialog.app_pages['updater']),
                section(5, description=tr('Autostart, Zeitpläne und automatische Analysen')),
                section(7, description=tr('Absturzerkennung, Wiederherstellung und Fehlerberichte')),
                section(dialog.hardware_page, activate=dialog.open_system))),
    ]
