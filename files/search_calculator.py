"""Recognize calculator queries and publish a native result in the search list."""
import re

from PySide6.QtCore import QLocale, QTimer
from PySide6.QtGui import QGuiApplication

from lumen_i18n import tr
from settings_process import SettingsProcess


def calculation(query):
    """A leading '=' is explicit. Otherwise leave names, dates and paths to search."""
    if query.startswith('='):
        return query[1:].strip()
    if len(query) > 256 or not re.match(r'[-+−(.,0-9]', query):
        return None
    if re.fullmatch(r'\d{4}-(?:0[1-9]|1[0-2])(?:-\d{2})?|\d{1,2}([./])\d{1,2}\1\d{2,4}', query):
        return None
    if not any(c.isdecimal() for c in query):
        return None
    if re.fullmatch(r'[0-9.,()+*/^%×÷−\s-]+', query):
        return query if re.search(r'[+*/^%×÷−-]', query.lstrip('+-− ')) else None
    if (re.search(r'\s(?:in|to|as|of|von)\s', query)
            and re.fullmatch(r'[\w.,()+*/^%×÷°µ− -]+', query) and '_' not in query):
        return query
    return None


class CalculationProcess(SettingsProcess):
    def __init__(self, parent):
        super().__init__(parent, 'lumen-calculate')

    def evaluate(self, expression, callback):
        args = ['--comma'] if QLocale().decimalPoint() == ',' else []
        self.run(args, callback, payload=expression, timeout_ms=1000)


class SearchCalculator:
    def __init__(self, controller):
        self.controller = controller
        self.worker = CalculationProcess(controller)
        self.timer = QTimer(controller, singleShot=True, interval=65)
        self.timer.timeout.connect(self.evaluate)
        self.expression = None
        self.copy_when_ready = False

    def cancel(self):
        self.timer.stop()
        self.worker.cancel()
        self.expression = None
        self.copy_when_ready = False

    def pending(self, expression):
        if len(expression) > 512:
            return self.controller.result(tr('Kein Rechenergebnis'), tr('Rechnung oder Einheiten prüfen.'),
                                          'math-info', '', 'accessories-calculator')
        self.expression = expression
        self.timer.start()
        return self.controller.result(tr('Rechnung'), tr('Wird berechnet …'),
                                      'math-wait', expression, 'accessories-calculator')

    def evaluate(self):
        self.worker.evaluate(self.expression, self.loaded)

    def activate(self, row):
        if row['kind'] == 'math-wait':
            self.copy_when_ready = True
            if self.timer.isActive():
                self.timer.stop()
                self.evaluate()
        elif row['kind'] == 'math':
            QGuiApplication.clipboard().setText(row['value'])
            self.controller.hideRequested.emit()

    def loaded(self, reply):
        c = self.controller
        if self.expression is None or c.conversation or c._hidden:
            return
        index = next((i for i, row in enumerate(c._results)
                      if row['kind'] == 'math-wait' and row['value'] == self.expression), None)
        if index is None:
            return
        value = reply.get('result')
        if isinstance(value, str) and value:
            row = c.result(value, tr('Ergebnis kopieren'), 'math', value, 'accessories-calculator')
        elif 'result' in reply and not c.query.lstrip().startswith('=') and any(ch.isalpha() for ch in self.expression):
            # A natural-language query such as “2 files in Downloads” still gets
            # its normal search results. An early Enter never submits it to AI.
            c._results.pop(index)
            if c._selection > index:
                c._selection -= 1
            self.copy_when_ready = False
            c.publish_results()
            return
        else:
            detail = (tr('Rechnung oder Einheiten prüfen.') if 'result' in reply else
                      tr('Der lokale Rechner ist nicht verfügbar.'))
            row = c.result(tr('Kein Rechenergebnis'), detail, 'math-info', '', 'accessories-calculator')
        c._results[index] = row
        copy = self.copy_when_ready and c._selection == index
        self.copy_when_ready = False
        c.publish_results()
        if copy:
            self.activate(row)
