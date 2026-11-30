"""Compositor backdrop for native Wayland windows."""
from pathlib import Path


def prepare_frost_window(window):
    """Attach the installed Qt backdrop plugin before the Wayland window is mapped."""
    from PySide6.QtCore import QPluginLoader
    from PySide6.QtWidgets import QApplication
    app = QApplication.instance()
    if app.platformName() != 'wayland':
        return
    if not hasattr(app, '_frost_loader'):
        app._frost_loader = QPluginLoader(str(Path(__file__).with_name('liblumenfrost.so')), app)
    plugin = app._frost_loader.instance()
    if plugin is not None:
        plugin.watch(window)
