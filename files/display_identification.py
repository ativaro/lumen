"""Show the settings page's monitor labels on their matching native outputs."""
from pathlib import Path

from PySide6.QtCore import QPluginLoader
from PySide6.QtWidgets import QApplication


def _plugin():
    app = QApplication.instance()
    if not hasattr(app, '_display_identification_loader'):
        path = Path(__file__).with_name('liblumendisplayidentification.so')
        app._display_identification_loader = QPluginLoader(str(path), app)
    return app._display_identification_loader.instance()


def x11_outputs():
    plugin = _plugin()
    return plugin.x11Outputs() if plugin else []


class DisplayIdentification:
    def __init__(self, parent):
        self.parent = parent
        self.plugin = _plugin()

    def show_outputs(self, outputs):
        from appearance_tokens import RADII
        labels = {connector: number for number, connector in outputs}
        if not self.plugin or len(labels) != len(outputs):
            self.clear()
            return False
        theme = QApplication.instance().property('lumenDesign')
        return self.plugin.showOutputs(self.parent, labels, RADII.get(theme, 8))

    def clear(self):
        if self.plugin:
            self.plugin.clear(self.parent)
