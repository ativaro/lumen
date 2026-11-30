"""Open the existing display controls without initializing unrelated settings pages."""
import sys

from PySide6.QtGui import QIcon
from PySide6.QtWidgets import QDialog, QVBoxLayout

from app import create_app
from desktop_design import AppHeader, PAGE_MARGIN, PAGE_SPACING
from lumen_activation import SingleWindow, present
from lumen_i18n import tr
from settings_displays import Displays
from window_frost import prepare_frost_window
from window_geometry import fit


def main():
    app = create_app()
    app.setApplicationName('lumen-display-switch')
    app.setDesktopFileName('lumen-display-switch')
    app.setApplicationDisplayName(tr('Bildschirme'))
    activation = SingleWindow('org.lumen.DisplaySwitch')
    if activation.running:
        return activation.forward()
    window = QDialog()
    window.setWindowTitle(tr('Bildschirme'))
    window.setWindowIcon(QIcon.fromTheme('preferences-desktop-display'))
    prepare_frost_window(window)
    layout = QVBoxLayout(window)
    layout.setContentsMargins(PAGE_MARGIN, PAGE_MARGIN, PAGE_MARGIN, PAGE_MARGIN)
    layout.setSpacing(PAGE_SPACING)
    layout.addWidget(AppHeader(tr('Bildschirme')))
    displays = Displays(window)
    layout.addWidget(displays, 1)
    displays.request_activation = True
    def reopen(_request):
        if displays.editor is None:
            displays.request_activation = True
            displays.refresh_if_visible()
        present(window)
    activation.bind(reopen)
    fit(window, (740, 420))
    window.show()
    return app.exec()


if __name__ == '__main__':
    sys.exit(main())
