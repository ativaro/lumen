from settings_theme_library import PackageThemePicker


class IconSettings(PackageThemePicker):
    helper = 'lumen-icons'
    title = 'Symboldesign'
    samples = ('Ordner', 'Dokument', 'Papierkorb')
    sample_width = 48
    load_error = 'Symboldesigns konnten nicht geladen werden.'
    missing = 'Das Symboldesign ist nicht mehr verfügbar. Lade die Liste neu.'
    saved = 'Symboldesign übernommen.'
    changed_message = 'Die Auswahl wurde inzwischen geändert. Lade die Symboldesigns neu.'
    apply_error = 'Der Desktop hat das Symboldesign nicht bestätigt.'
    manage_label = 'Symboldesigns verwalten'
    remove_label = 'Ausgewähltes Symboldesign entfernen …'
    online_label = 'Weitere Symboldesigns beziehen …'
    package_label = 'Symbolpakete'
    install_title = 'Symboldesign hinzufügen'
    remove_title = 'Symboldesign entfernen'
    removed_message = 'Symboldesign in den Papierkorb verschoben.'
    package_error = 'Kein lesbares Symboldesign gefunden. Wähle ein Paket mit index.theme und Symbolgrafiken.'
    protected_message = 'Dieses Design wird verwendet oder gehört zum Desktop.'
    remove_hint = 'Entfernt ein persönliches Symboldesign, das keine anderen Designs benötigen.'
    store = 'icons.knsrc'
