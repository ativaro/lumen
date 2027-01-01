"""Shared native application themes; never writes KDE settings."""
from lumen_i18n import tr
from pathlib import Path
from PySide6.QtCore import QRectF, Qt
from PySide6.QtGui import QColor, QIcon, QLinearGradient, QPainter, QPainterPath, QPalette, QPixmap, QRadialGradient

from desktop_design import MENU_STYLE

from appearance_tokens import DEFAULT_DESIGN, DESIGNS, DESCRIPTIONS, COLORS, FROST_STOPS, RADII, normalize_design


def stylesheet(name):
    name = normalize_design(name)
    radius = RADII[name]
    danger = 'palette(text)' if name == 'system' else '#ab3539' if name in ('atelier', 'clear', 'frosted') else '#ffb9b4'
    style = Path(__file__).with_name('files.qss').read_text() + Path(__file__).with_name('gallery.qss').read_text()
    style = style.replace('@files@', Path(__file__).parent.as_posix())
    style += f"""
QPushButton {{ border-radius: {radius}px; }}
QPushButton#toolButton, QPushButton#iconButton {{ border-radius: {min(radius, 12)}px; }}
QLineEdit, QComboBox, QPlainTextEdit, QAbstractSpinBox[inset="true"] {{ border-radius: {min(radius, 12)}px; }}
QFrame#searchSurface {{ border-radius: {radius + 10}px; }}
QFrame#searchInput {{ border-radius: {radius + 14}px; }}
QPushButton#searchSend {{ border-radius: {radius + 4}px; }}
QPushButton#themeChoice {{ border-radius: {radius}px; }}
QFrame#appCard {{ background: palette(base); border: 1px solid palette(mid); border-radius: {radius}px; }}
QPushButton#danger:enabled, QPushButton#galleryTrash:enabled {{ color: {danger}; }}
QMessageBox#panoramaQuestion QPushButton#danger {{ border-color: {danger}; }}

"""
    if name == 'glass':
        style += """
QFrame#searchSurface {
    background: qlineargradient(x1:0, y1:0, x2:1, y2:1,
        stop:0 rgba(57, 85, 100, 230), stop:0.5 rgba(28, 52, 66, 236), stop:1 rgba(41, 73, 89, 230));
    border: 1px solid rgba(173, 208, 224, 125);
}
QFrame#searchInput { background: rgba(190, 225, 239, 12); border-color: rgba(190, 225, 239, 125); }
QPushButton#toolButton, QPushButton#iconButton, QPushButton#quiet,
QPushButton#sideAction, QPushButton#crumb, QPushButton#chip, QPushButton#shelfButton,
QPushButton#assistantButton { background: transparent; }
QPushButton#toolButton:hover, QPushButton#iconButton:hover, QPushButton#quiet:hover,
QPushButton#sideAction:hover, QPushButton#crumb:hover, QPushButton#chip:checked,
QPushButton#shelfButton:hover, QPushButton#assistantButton:hover { background: palette(midlight); }
"""
    elif name in ('frosted', 'frosted-dark'):
        light = name == 'frosted'
        # One translucent backing layer. Content, editors and the Reader paint on solid surfaces.
        rim = 'rgba(255,255,255,185)' if light else 'rgba(207,236,255,101)'
        wash = 'rgba(255,255,255,26)' if light else 'rgba(167,214,241,12)'
        card = 'rgba(249,253,255,108)' if light else 'rgba(202,227,243,14)'
        hover = 'rgba(248,253,255,189)' if light else 'palette(midlight)'
        style += f"""
QPushButton#themeChoice, QPushButton#settingsSection {{
    background: {card}; border-color: {rim};
}}
QPushButton#themeChoice:hover, QPushButton#settingsSection:hover {{ background: {hover}; }}
QPushButton#themeChoice:checked, QPushButton#themeChoice:focus, QPushButton#settingsSection:focus {{
    background: palette(base); border: 2px solid palette(highlight);
}}
QFrame#searchSurface {{ background: palette(window); border: 1px solid palette(mid); }}
QStackedWidget#filesStack, QWidget#filesSurface, QFrame#tabStrip,
QScrollArea#settingsSheet, QScrollArea#settingsSheet > QWidget#qt_scrollarea_viewport,
QWidget#settingsSheetBody {{ background: transparent; }}
QFrame#sidebar {{ background: {wash}; border-right: 1px solid {rim}; }}
QFrame#appHeader {{ background: {wash}; border-bottom: 1px solid {rim}; }}
"""
    return style + MENU_STYLE


def apply_design(app, name):
    name = normalize_design(name)
    app.setProperty('lumenDesign', name)
    app.setProperty('lumenFrostStops', FROST_STOPS.get(name, []))
    loader = getattr(app, '_frost_loader', None)
    if loader and loader.isLoaded():
        loader.instance().themeChanged.emit()
    if name == 'system':
        from lumen_application import apply_system_appearance
        app.setStyleSheet('')
        app.setPalette(app.style().standardPalette())
        apply_system_appearance(app, Path.home() / '.config/kdeglobals')
        return
    from studio_design import font
    app.setFont(font(14))
    window, base, alternate, text, button, border, muted, accent, on_accent = COLORS[name]
    palette = QPalette()
    for role, value in [(QPalette.Window, window), (QPalette.Base, base), (QPalette.AlternateBase, alternate),
        (QPalette.Text, text), (QPalette.WindowText, text), (QPalette.ButtonText, text),
        (QPalette.Button, button), (QPalette.Mid, border), (QPalette.Midlight, alternate),
        (QPalette.Dark, muted), (QPalette.PlaceholderText, muted), (QPalette.Link, accent),
        (QPalette.Highlight, accent), (QPalette.HighlightedText, on_accent),
        (QPalette.ToolTipBase, base), (QPalette.ToolTipText, text)]:
        palette.setColor(role, QColor(value))
    for role in (QPalette.Text, QPalette.WindowText, QPalette.ButtonText):
        palette.setColor(QPalette.Disabled, role, QColor(muted))
    app.setStyleSheet(''); app.setPalette(palette)
    QIcon.setThemeName('breeze-dark' if QColor(window).lightness() < 128 else 'breeze')
    app.setStyleSheet(stylesheet(name))


def theme_icon(name):
    """Small native swatch showing the actual surface, accent and button shape."""
    window, base, _, foreground, _, border, _, accent, on_accent = COLORS[name]
    image = QPixmap(200, 120); image.setDevicePixelRatio(2); image.fill(Qt.transparent)
    painter = QPainter(image); painter.setRenderHint(QPainter.Antialiasing)
    if name in FROST_STOPS:
        # Show a blurred backdrop through a pane in the miniature as well.
        clip = QPainterPath()
        clip.addRoundedRect(QRectF(1, 1, 98, 58), 8, 8)
        painter.save()
        painter.setClipPath(clip)
        sky = QLinearGradient(0, 55, 80, 0)
        sky.setColorAt(0, QColor('#273957')); sky.setColorAt(1, QColor('#81caca'))
        painter.fillRect(clip.boundingRect(), sky)
        light = QRadialGradient(25, 15, 50)
        light.setColorAt(0, QColor('#f2ba94')); light.setColorAt(1, QColor('#00f2ba94'))
        painter.fillRect(clip.boundingRect(), light)
        pane = QLinearGradient(0, 0, 99, 50)
        for position, stop in zip((0, .45, 1), FROST_STOPS[name]):
            pane.setColorAt(position, QColor(stop))
        painter.setBrush(pane); painter.setPen(QColor(255, 255, 255, 145))
        painter.drawRoundedRect(QRectF(7, 6, 86, 48), 8, 8)
        painter.restore()
        painter.setPen(QColor(foreground)); painter.drawLine(15, 17, 61, 17)
        painter.drawLine(15, 22, 45, 22)
        painter.setPen(Qt.NoPen); painter.setBrush(QColor(accent))
        painter.drawRoundedRect(QRectF(15, 33, 42, 12), 5, 5)
        painter.end()
        return QIcon(image)
    painter.setPen(QColor(border)); painter.setBrush(QColor(base))
    painter.drawRoundedRect(QRectF(1, 1, 98, 58), 8, 8)
    painter.setPen(Qt.NoPen); painter.setBrush(QColor(window))
    painter.drawRoundedRect(QRectF(7, 8, 86, 16), 4, 4)
    painter.setPen(QColor(foreground)); painter.drawLine(13, 16, 62, 16)
    painter.setPen(Qt.NoPen); painter.setBrush(QColor(accent))
    radius = min(RADII[name] / 2, 10)
    painter.drawRoundedRect(QRectF(7, 32, 48, 20), radius, radius)
    painter.setPen(QColor(on_accent)); painter.drawLine(17, 42, 43, 42)
    painter.setPen(QColor(border)); painter.setBrush(Qt.NoBrush)
    painter.drawRoundedRect(QRectF(61, 32, 31, 20), radius, radius)
    painter.end()
    return QIcon(image)
