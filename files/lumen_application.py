"""Shared QApplication startup for native Lumen windows."""
import os
from pathlib import Path
import sys

from PySide6.QtCore import QFileSystemWatcher, QSettings, QStandardPaths, Qt
from PySide6.QtGui import QColor, QFont, QIcon, QPalette
from PySide6.QtWidgets import QApplication


def apply_system_appearance(app, path):
    kde = QSettings(str(path), QSettings.IniFormat)
    palette = QPalette(app.palette())
    for role, group, key in [
            (QPalette.Window, 'Window', 'BackgroundNormal'),
            (QPalette.WindowText, 'Window', 'ForegroundNormal'),
            (QPalette.Base, 'View', 'BackgroundNormal'),
            (QPalette.AlternateBase, 'View', 'BackgroundAlternate'),
            (QPalette.Text, 'View', 'ForegroundNormal'),
            (QPalette.Button, 'Button', 'BackgroundNormal'),
            (QPalette.ButtonText, 'Button', 'ForegroundNormal'),
            (QPalette.Highlight, 'Selection', 'BackgroundNormal'),
            (QPalette.HighlightedText, 'Selection', 'ForegroundNormal'),
            (QPalette.ToolTipBase, 'Tooltip', 'BackgroundNormal'),
            (QPalette.ToolTipText, 'Tooltip', 'ForegroundNormal'),
            (QPalette.Link, 'View', 'ForegroundLink')]:
        value = kde.value(f'Colors:{group}/{key}')
        if value:
            try:
                palette.setColor(role, QColor(*map(int, value if isinstance(value, list) else value.split(','))))
            except (TypeError, ValueError):
                pass
    base, text = palette.color(QPalette.Base), palette.color(QPalette.Text)
    for role, weight in [(QPalette.Mid, .18), (QPalette.Midlight, .035),
                         (QPalette.Dark, .65), (QPalette.PlaceholderText, .65)]:
        palette.setColor(role, QColor(*(round(a + (b - a) * weight) for a, b in zip(base.getRgb()[:3], text.getRgb()[:3]))))
    palette.setColor(QPalette.Disabled, QPalette.Text, palette.color(QPalette.PlaceholderText))
    palette.setColor(QPalette.Disabled, QPalette.ButtonText, palette.color(QPalette.PlaceholderText))
    changed = palette != app.palette()
    if changed:
        # Qt resolves palette(...) when polishing a stylesheet. Drop cached widget
        # colors before applying a different system palette to already open windows.
        app.setStyleSheet('')
    app.setPalette(palette)
    # QSettings exposes keys in the INI [General] section at the root.
    description = kde.value('font')
    if description:
        parts = description if isinstance(description, list) else description.split(',')
        try:
            font = QFont(parts[0])
            font.setPointSizeF(float(parts[1]))
            app.setFont(font)
        except (IndexError, ValueError):
            pass
    theme = kde.value('Icons/Theme', 'breeze-dark' if base.lightness() < 128 else 'breeze')
    # Use the installed variant so a light icon pack stays legible on dark KDE colors.
    if theme.endswith(('-light', '-dark')):
        variant = theme.rsplit('-', 1)[0] + ('-dark' if base.lightness() < 128 else '-light')
        if any((Path(root) / variant / 'index.theme').exists() for root in QIcon.themeSearchPaths()):
            theme = variant
    QIcon.setThemeName(theme)
    if changed or not app.styleSheet():
        from appearance import stylesheet
        app.setStyleSheet(stylesheet('system'))


def create_app(appearance=None, *, reader_display=False):
    from lumen_paths import require_test_profile
    require_test_profile()
    arguments = sys.argv
    if (reader_display and os.environ.get('XDG_SESSION_TYPE') == 'wayland'
            and os.environ.get('DISPLAY') and not os.environ.get('QT_QPA_PLATFORM')
            and '-platform' not in arguments and '--platform' not in arguments
            and QSettings('Lumen', 'Files').value('readerXWayland', False, type=bool)):
        # Apply to this GUI only. PDF workers and other launched apps choose their own platform.
        arguments = [*arguments, '-platform', 'xcb;wayland']
    app = QApplication(arguments)
    def dispose_windows():
        # Qt processes deferred deletion after all aboutToQuit shutdown slots.
        # Keep QObject owners out of interpreter-exit garbage collection.
        for window in app.topLevelWidgets():
            # QCompleter and Qt own their popup widgets, including parentless ones.
            if window.windowType() not in (Qt.Popup, Qt.ToolTip):
                window.deleteLater()
    app.aboutToQuit.connect(dispose_windows)
    app.setApplicationName('lumen-files')
    app.setApplicationDisplayName('Lumen Files')
    app.setDesktopFileName('lumen-files')
    from lumen_i18n import install
    install(app)
    kde = QSettings(str(Path.home() / '.config/kdeglobals'), QSettings.IniFormat)
    QIcon.setThemeSearchPaths([str(Path(path) / 'icons') for path in
                             QStandardPaths.standardLocations(QStandardPaths.GenericDataLocation)]
                             + QIcon.themeSearchPaths())
    QIcon.setThemeName(kde.value('Icons/Theme', 'breeze-dark'))
    from appearance import DEFAULT_DESIGN, apply_design, normalize_design
    app.setStyle('Fusion')
    preferences = QSettings('Lumen', 'Assistant')
    apply_design(app, appearance or preferences.value('appearance', DEFAULT_DESIGN))
    paths = [Path.home() / '.config/kdeglobals', Path(preferences.fileName())]
    app.theme_watcher = QFileSystemWatcher(app)
    def watch_theme_paths():
        for path in paths:
            parent = next(p for p in path.parents if p.is_dir())
            for candidate in (parent, path):
                if candidate.exists() and str(candidate) not in app.theme_watcher.files() + app.theme_watcher.directories():
                    app.theme_watcher.addPath(str(candidate))
    def update_theme(changed):
        preferences.sync()
        design = preferences.value('appearance', DEFAULT_DESIGN)
        design = normalize_design(design)
        if design != app.property('lumenDesign') or (design == 'system' and changed == str(paths[0])):
            apply_design(app, design)
        watch_theme_paths()
    app.theme_watcher.fileChanged.connect(update_theme)
    app.theme_watcher.directoryChanged.connect(update_theme)
    app.reload_theme = lambda: update_theme('')
    watch_theme_paths()
    return app
