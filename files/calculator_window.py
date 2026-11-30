"""Local calculator opened by the calculator key or lumen-search --calculator."""
import sys

from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QIcon, QTextOption
from PySide6.QtWidgets import QApplication, QDialog, QLabel, QLineEdit, QPlainTextEdit, QPushButton, QVBoxLayout

from desktop_design import AppHeader, PAGE_MARGIN, PAGE_SPACING
from lumen_activation import SingleWindow, present
from lumen_i18n import tr
from search_calculator import CalculationProcess
from studio_design import font
from window_frost import prepare_frost_window
from window_geometry import fit


class Calculator(QDialog):
    def __init__(self):
        super().__init__()
        self.setWindowTitle(tr('Lumen-Rechner'))
        prepare_frost_window(self)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(PAGE_MARGIN, PAGE_MARGIN, PAGE_MARGIN, PAGE_MARGIN)
        layout.setSpacing(PAGE_SPACING)
        layout.addWidget(AppHeader(tr('Taschenrechner')))
        self.expression = QLineEdit()
        self.expression.setAccessibleName(tr('Rechnung'))
        self.expression.setPlaceholderText(tr('Rechnung eingeben, z. B. 2,5 km in m'))
        self.expression.setClearButtonEnabled(True)
        layout.addWidget(self.expression)
        result_label = QLabel(tr('Ergebnis'))
        layout.addWidget(result_label)
        self.output = QPlainTextEdit()
        self.output.setReadOnly(True)
        self.output.setAccessibleName(result_label.text())
        self.output.setWordWrapMode(QTextOption.WrapAtWordBoundaryOrAnywhere)
        self.output.setFont(font(20))
        layout.addWidget(self.output, 1)
        self.copy = QPushButton(tr('Ergebnis kopieren'))
        self.copy.setAutoDefault(False)
        self.copy.setToolTip(tr('Enter kopiert das Ergebnis.'))
        self.copy.setEnabled(False)
        self.copy.clicked.connect(self.copy_result)
        layout.addWidget(self.copy, 0, Qt.AlignRight)
        self.worker = CalculationProcess(self)
        self.timer = QTimer(self, singleShot=True, interval=65)
        self.timer.timeout.connect(self.evaluate)
        self.copy_pending = False
        self.expression.textChanged.connect(self.changed)
        self.expression.returnPressed.connect(self.accept_input)
        self.expression.setFocus()

    def changed(self, text):
        self.timer.stop()
        self.worker.cancel()
        self.copy_pending = False
        self.copy.setEnabled(False)
        self.copy.setText(tr('Ergebnis kopieren'))
        self.output.clear()
        if len(text.strip()) > 512:
            self.output.setPlainText(tr('Rechnung oder Einheiten prüfen.'))
        elif text.strip():
            self.timer.start()

    def evaluate(self):
        self.worker.evaluate(self.expression.text().strip(), self.loaded)

    def loaded(self, reply):
        result = reply.get('result')
        if isinstance(result, str) and result:
            self.output.setPlainText(result)
            self.copy.setEnabled(True)
            if self.copy_pending:
                self.copy_result()
        else:
            self.output.setPlainText(tr('Rechnung oder Einheiten prüfen.') if 'result' in reply
                                     else tr('Der lokale Rechner ist nicht verfügbar.'))
        self.copy_pending = False

    def accept_input(self):
        if self.copy.isEnabled():
            self.copy_result()
        elif self.timer.isActive() or self.worker.job is not None:
            self.copy_pending = True
            if self.timer.isActive():
                self.timer.stop()
                self.evaluate()

    def copy_result(self):
        QApplication.clipboard().setText(self.output.toPlainText())
        self.copy.setText(tr('Ergebnis kopiert'))

    def activate(self, _request):
        present(self)
        self.expression.setFocus()


def main():
    from app import create_app
    app = create_app()
    app.setApplicationName('lumen-calculator')
    app.setDesktopFileName('lumen-calculator')
    app.setApplicationDisplayName(tr('Lumen-Rechner'))
    app.setWindowIcon(QIcon.fromTheme('accessories-calculator'))
    app.setQuitOnLastWindowClosed(False)
    instance = SingleWindow('org.lumen.Calculator')
    if instance.running:
        return instance.forward()
    window = Calculator()
    fit(window, (540, 340))
    instance.bind(window.activate)
    clipboard = app.clipboard()

    def quit_if_idle():
        if not window.isVisible() and not clipboard.ownsClipboard():
            app.quit()

    def closed():
        window.expression.clear()
        quit_if_idle()

    window.finished.connect(closed)
    clipboard.dataChanged.connect(quit_if_idle)
    window.show()
    return app.exec()


if __name__ == '__main__':
    sys.exit(main())
