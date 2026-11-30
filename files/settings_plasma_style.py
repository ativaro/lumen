from settings_theme_library import PackageThemePicker


class PlasmaStyleSettings(PackageThemePicker):
    helper = 'lumen-plasma-style'
    title = 'Plasma-Stil'
    samples = ('Panel', 'Kalender', 'Schaltfläche')
    sample_width = 96
    load_error = 'Plasma-Stile konnten nicht geladen werden.'
    missing = 'Der Plasma-Stil ist nicht mehr verfügbar. Lade die Liste neu.'
    saved = 'Plasma-Stil übernommen.'
    changed_message = 'Die Auswahl wurde inzwischen geändert. Lade die Plasma-Stile neu.'
    apply_error = 'Der Desktop hat den Plasma-Stil nicht bestätigt.'
    manage_label = 'Plasma-Stile verwalten'
    remove_label = 'Ausgewählten Stil entfernen …'
    online_label = 'Weitere Plasma-Stile beziehen …'
    package_label = 'Plasma-Stilpakete'
    install_title = 'Plasma-Stil hinzufügen'
    remove_title = 'Plasma-Stil entfernen'
    removed_message = 'Plasma-Stil in den Papierkorb verschoben.'
    package_error = 'Kein Plasma-6-Stil gefunden. Wähle ein Paket mit einem einzelnen Stil.'
    protected_message = 'Dieser Stil wird verwendet oder gehört zum Desktop.'
    store = 'plasma-themes.knsrc'
    remove_hint = 'Entfernt einen persönlichen Stil, den kein anderes Design verwendet.'
