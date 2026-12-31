"""Settings pages reachable from the launcher and the global search."""
from functools import lru_cache
import re
import unicodedata

from lumen_i18n import tr


# The target is a SettingsDialog page index attribute or a key in its app_pages.
# Aliases describe the controls people actually find after following the result.
PAGES = (
    ('--appearance', 'appearance_page', 'Sprache und Darstellung', 'erscheinungsbild darstellung design theme themes graphite frosted appearance unschärfe blur sprache oberflächensprache language'),
    ('--system-settings', 'hardware_page', 'Lumen System', 'hardware ram cpu systemmonitor'),
    ('--ai-access', 'ai_page', 'Vorgaben für Gespräche', 'ki zugang anbieter verbinden api schlüssel key openai chatgpt anthropic claude ollama provider connect account'),
    ('--models', 'models_page', 'Modelle & Ressourcen', 'modell models gpu zeitlimit timeout'),
    ('--personality', 'persona_page', 'Persönlichkeit', 'persona personality anrede antwortstil'),
    ('--speech', 'speech_input_page', 'Spracheingabe', 'diktat diktieren dictation microphone mikrofon'),
    ('--speech-output', 'speech_output_page', 'Stimme & Vorlesen', 'sprachausgabe vorlesen text to speech voice'),
    ('--server-connection', 'server_page', 'Serververbindung', 'server verbindung connection kopplung pairing'),
    ('--sync', 'sync_page', 'Lokaler Datenabgleich', 'abgleich sync synchronisierung synchronisation local data'),
    ('--compose', 'translate', 'Lumen Compose', 'compose übersetzen umformulieren korrigieren schreibstil zielsprache startmodus translate rewrite style target language'),
    ('--notifications', 'notification', 'Meldungen und Ruhezeit', 'lumen notification quiet hours benachrichtigungen mitteilungen notifications'),
    ('--notice-rules', 'notice_rules_page', 'Mitteilungen pro App', 'benachrichtigungen popups absender notifications popup sender'),
    ('--event-sounds', 'event_sounds_page', 'Ereignistöne', 'ereigniston benachrichtigungston mitteilungston notification event sounds alerts'),
    ('--sound-theme', 'sound_theme_page', 'Systemklänge', 'klangschema systemtöne stummschalten klangdesign klangpaket installieren sound theme system sounds mute install sound package'),
    ('--search-settings', 'search', 'Lumen-Suche', 'suche suchquellen suchverlauf suchoptionen ortssuche search sources bookmark search preferences'),
    ('--displays', 'displays_page', 'Bildschirme', 'monitor displays monitors monitore identifizieren identify bildschirmnummern bildschirmauflösung auflösung skalierung resolution scaling refresh rate spiegeln spiegelung beamer projektor mirror projector aktive active einschalten ausschalten enable disable'),
    ('--night-light', 'night_light_page', 'Nachtlicht', 'nachtmodus blaulichtfilter farbtemperatur bildschirmfarben night light blue light filter color temperature'),
    ('--day-night', 'day_night_page', 'Tages- und Nachtzeiten', 'sonnenaufgang sonnenuntergang tagesbeginn nachtbeginn dämmerung sunrise sunset day night cycle twilight'),
    ('--keyboard-layouts', 'keyboard_layouts_page', 'Tastaturbelegungen', 'tastaturlayout tastatursprache belegung tastaturbelegung keyboard layouts languages xkb qwertz qwerty dvorak'),
    ('--keyboard', 'keyboard_page', 'Tastatur', 'keyboard tastatur tastenwiederholung verzögerung wiederholrate numlock num lock ziffernblock repeat rate delay'),
    ('--shortcuts', 'shortcut_page_index', 'Tastenkürzel', 'tastaturkurzbefehle tastenkombination anwendungsstart app starten hotkeys keyboard shortcuts launch app'),
    ('--fonts', 'fonts_page', 'Systemschriften', 'schrift schriftart schriftgröße schriftgroesse fonts typeface font size'),
    ('--font-smoothing', 'smoothing_page', 'Schriftglättung', 'schriftglättung antialiasing subpixel hinting font smoothing'),
    ('--toolbars', 'toolbars_page', 'Symbolleisten und Menüs', 'werkzeugleiste toolbars menus'),
    ('--gtk-style', 'gtk_style_page', 'GTK-Anwendungsstil', 'gtk3 gtk4 gnome gtk theme anwendungsstil'),
    ('--app-style', 'app_style_page', 'Anwendungsstil', 'widget stil qt application style'),
    ('--window-rules', 'window_rules_page', 'Fensterregeln', 'app fenster maximieren vordergrund bildschirm pro app monitor fensterplatzierung window rules application maximize keep above display per app window placement'),
    ('--window-frames', 'frames_page', 'Fensterrahmen', 'fensterdekoration titelleiste randbreite knöpfe window decorations frames titlebar buttons window borders'),
    ('--effects', 'effects_page', 'Arbeitsflächeneffekte', 'blur unschärfe verwischen desktop effects kwin bildschirmlupe zoom effekte'),
    ('--plasma-style', 'plasma_style_page', 'Plasma-Stil', 'plasma stil panel style'),
    ('--icons', 'icons_page', 'Symbole', 'icon icons symboldesign'),
    ('--colors', 'colors_page', 'Systemfarben', 'farben farbschema akzentfarbe farbvariante importieren accent palette scheme import colors colours'),
    ('--pointer', 'pointer_page', 'Maus & Touchpad', 'zeigergeschwindigkeit linkshänder scrollrichtung tippen trackpad mouse pointer speed tap to click left handed natural scrolling rechtsklick mittelklick zwei finger randscrollen beschleunigung ziehen two finger edge scrolling right click middle click acceleration drag'),
    ('--cursor', 'cursor_page', 'Mauszeiger', 'cursor pointer zeigergröße'),
    ('--proxy', 'proxy_page', 'Netzwerk-Proxy', 'proxy pac'),
    ('--wallpaper', 'wallpaper_page', 'Hintergrundbild', 'hintergrund wallpaper desktop background'),
    ('--bluetooth', 'bluetooth_page', 'Bluetooth', 'koppeln kopplung pairing'),
    ('--network-profiles', 'network_profiles_page', 'Netzwerkverbindungen', 'netzwerk wlan wifi wi-fi ethernet dns routing ip network connections vpn wireguard import automatisch verbinden connect automatically netzwerkprofil profil entfernen vergessen forget remove profile'),
    ('--hotspot', 'hotspot_page', 'WLAN-Hotspot', 'hotspot tethering access point internet teilen share'),
    ('--default-apps', 'default_apps_page', 'Standardprogramme', 'standardbrowser standardmail default apps browser'),
    ('--autostart', 'autostart_page', 'Autostart', 'anmeldeprogramme anmeldeskripte abmeldeskripte skripte sitzung login logout scripts startup applications'),
    ('--online-accounts', 'accounts_page', 'Online-Konten', 'cloud konten accounts webdav dropbox onedrive google drive'),
    ('--troubleshooter', 'troubleshooter_page', 'Hilfe und Diagnose', 'lumen troubleshooter diagnose fehlerbehebung diagnostics troubleshooting'),
)

# Dialog results have their own title but open over the corresponding settings page.
DESTINATIONS = PAGES + (
    ('--server-programs', 'server_page', 'Programme für Lumen', 'programme programs for für lumen mcp'),
    ('--computer', 'server_page', 'Befehle auf diesem Rechner', 'befehle rechner lumen an diesem computer commands on this file transfers ki modell ai model ollama lokales'),
    ('--krunner-modules', 'search', 'KRunner-Module',
     'plasma suchergebnisse suchmodule favoriten reihenfolge priorität searches plugins favorites favourites order priority'),
)


def requested_page(dialog, arguments):
    flags = set(arguments)
    if flags.intersection({'--hidden-wifi', '--import-wireguard'}):
        flags.add('--network-profiles')
    # Preserve the launcher's precedence if older callers supply multiple flags.
    for flag, target, _, _ in reversed(DESTINATIONS):
        if flag in flags:
            return dialog.app_pages[target] if target in ('search', 'notification', 'translate') else getattr(dialog, target)
    return None


def words(text):
    normalized = unicodedata.normalize('NFKD', text.casefold())
    plain = ''.join(char for char in normalized if not unicodedata.combining(char))
    return tuple(re.findall(r'[^\W_]+', plain))


@lru_cache(maxsize=1)
def search_index():
    rows = []
    for flag, _, title, aliases in DESTINATIONS:
        name = tr(title)
        title_words = words(name)
        alias_words = frozenset(words(aliases))
        terms = alias_words.union(title_words, words(title))
        rows.append((flag, name, title_words, terms, alias_words))
    return rows


def matching_pages(query):
    if '/' in query or query.startswith(('.', '~')):
        return []
    tokens = words(query)
    general = ('einstellungen', 'einstellung', 'settings')
    if tokens and any(w in general for w in tokens) and all(w in (*general, 'lumen') for w in tokens):
        return [(tr('Lumen Einstellungen'), '')]
    terms = tuple(w for w in tokens if w not in general)
    if not terms or not any(len(w) >= 2 for w in terms):
        return []
    matches = []
    for flag, name, title, keywords, aliases in search_index():
        if all(any(word.startswith(term) for word in keywords) for term in terms):
            rank = (terms != title, not all(term in aliases for term in terms),
                    not all(term in title for term in terms),
                    not all(term in keywords for term in terms), name.casefold())
            matches.append((rank, name, flag))
    return [(name, flag) for _, name, flag in sorted(matches)[:6]]
