from PySide6.QtCore import QProcess
from PySide6.QtWidgets import QPushButton
from lumen_i18n import tr
from lumen_launch import executable
from settings_theme_picker import ThemePicker
from settings_theme_library import PackageThemePicker


class AppStyleSettings(ThemePicker):
    helper = 'lumen-app-style'
    title = 'Anwendungsstil'
    samples = ('Schaltfläche', 'Kontrollkästchen', 'Regler')
    sample_width = 112
    load_error = 'Anwendungsstile konnten nicht geladen werden.'
    missing = 'Der Anwendungsstil ist nicht mehr verfügbar. Lade die Liste neu.'
    saved = 'Anwendungsstil übernommen.'
    changed_message = 'Die Auswahl wurde inzwischen geändert. Lade die Anwendungsstile neu.'
    apply_error = 'Der Desktop hat den Anwendungsstil nicht bestätigt.'

    def __init__(self, parent):
        super().__init__(parent)
        self.configurable = set()
        self.options = QPushButton(tr('Stildetails …'))
        self.options.setAutoDefault(False)
        self.options.clicked.connect(self.open_options)
        self.actions.insertWidget(self.actions.count() - 1, self.options)
        self.options.hide()

    def loaded(self, reply):
        self.configurable = {row['id'] for row in reply.get('themes', []) if row.get('options')}
        super().loaded(reply)

    def controls(self):
        super().controls()
        if hasattr(self, 'options'):
            self.options.setVisible(self.theme.currentData() in self.configurable)
            self.options.setEnabled(bool(self.state) and not self.busy and not self.stale and not self.selection_locked())

    def open_options(self):
        try:
            program = executable('lumen-app-style-platform')
            ok, _ = QProcess.startDetached(program, ['--style-options', self.theme.currentData()])
        except FileNotFoundError:
            ok = False
        self.status.setText(tr('Nach Änderungen hier „Neu laden“ wählen.') if ok else tr('Das Programm konnte nicht geöffnet werden.'))


class GtkStyleSettings(PackageThemePicker):
    helper = 'lumen-app-style'
    command_prefix = '--gtk-'
    manage_label = 'GTK-Stile verwalten'
    remove_label = 'Ausgewählten Stil entfernen …'
    online_label = 'Weitere GTK-Stile beziehen …'
    package_label = 'GTK-Stilpakete'
    install_title = 'GTK-Stil hinzufügen'
    remove_title = 'GTK-Stil entfernen'
    removed_message = 'GTK-Stil in den Papierkorb verschoben.'
    package_error = 'Kein installierbarer GTK-3-Stil gefunden. Wähle ein Stilarchiv mit gtk.css.'
    protected_message = 'Dieser Stil wird verwendet oder ist Teil eines anderen Designs.'
    remove_hint = 'Entfernt einen ungenutzten persönlichen GTK-Stil.'
    store = 'gtk_themes.knsrc'
    title = 'GTK-Stil'
    samples = ('Schaltfläche', 'Kontrollkästchen', 'Regler')
    sample_width = 112
    load_error = 'Der GTK-Stil konnte nicht gelesen werden. Prüfe den Zugriff auf die GTK-Einstellungen.'
    missing = 'Die GTK-Vorschau ist nicht verfügbar. Lade die Stile neu.'
    saved = 'GTK-Stil übernommen.'
    changed_message = 'Der GTK-Stil hat sich geändert. Lade die Auswahl neu.'
    apply_error = 'GTK hat die Änderung nicht bestätigt. Lade die Einstellungen neu.'

    def controls(self):
        super().controls()
        if hasattr(self, 'remove') and any(entry.get('value') == self.theme.currentData()
                                           for entry in self.state.get('entries', [])):
            self.remove.setEnabled(False)
            self.remove.setToolTip(tr(self.protected_message))

    def changed(self):
        super().changed()
        if (not self.busy and self.state.get('outOfSync') and not self.selection_locked()
                and self.theme.currentData() == self.state.get('theme')):
            self.status.setText(tr('Die gespeicherten GTK-Stile unterscheiden sich. Mit „Übernehmen“ gleichst du sie ab.'))
