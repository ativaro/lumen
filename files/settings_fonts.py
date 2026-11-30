"""Choose desktop fonts in Lumen and preview them before publishing the changes."""
import math
from PySide6.QtCore import QLocale, Qt
from PySide6.QtGui import QFont, QTextCharFormat
from PySide6.QtWidgets import (QComboBox, QFontDialog, QFormLayout, QHBoxLayout, QLabel,
                               QPushButton, QTextEdit, QVBoxLayout, QWidget)
from lumen_i18n import tr
from settings_process import SettingsProcess


ROLES = {
    'font': 'Allgemeine Schrift', 'fixed': 'Festbreitenschrift', 'smallestReadableFont': 'Kleine Schrift',
    'toolBarFont': 'Symbolleisten', 'menuFont': 'Menüs', 'activeFont': 'Fenstertitel',
}


class FontSettings(QWidget):
    def __init__(self, parent):
        super().__init__(parent)
        self.backend = SettingsProcess(self, 'lumen-app-style')
        self.before = {}
        self.defaults = {}
        self.edited = {}
        self.locked = set()
        self.busy = self.stale = False
        self.message = ''
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        form = QFormLayout()
        form.setRowWrapPolicy(QFormLayout.WrapLongRows)
        layout.addLayout(form)
        self.role = QComboBox()
        for key, name in ROLES.items():
            self.role.addItem(tr(name), key)
        self.role.setAccessibleName(tr('Anwendungsbereich'))
        form.addRow(tr('Anwendungsbereich'), self.role)
        self.description = QLabel(wordWrap=True, textFormat=Qt.PlainText)
        layout.addWidget(self.description)
        self.choose = QPushButton(tr('Schrift wählen …'))
        self.choose.setAutoDefault(False)
        self.reset = QPushButton(tr('Standard verwenden'))
        self.reset.setAutoDefault(False)
        options = QHBoxLayout()
        options.addWidget(self.choose)
        options.addWidget(self.reset)
        options.addStretch()
        layout.addLayout(options)
        layout.addWidget(QLabel(tr('Vorschau')))
        self.preview = QTextEdit(readOnly=True)
        self.preview.setAccessibleName(tr('Schriftvorschau'))
        self.preview.document().documentLayout().documentSizeChanged.connect(self.size_preview)
        layout.addWidget(self.preview)
        actions = QHBoxLayout()
        self.apply = QPushButton(tr('Übernehmen'))
        self.apply.setObjectName('primary')
        self.reload = QPushButton(tr('Neu laden'))
        for btn in (self.apply, self.reload):
            btn.setAutoDefault(False)
            actions.addWidget(btn)
        actions.addStretch()
        layout.addLayout(actions)
        self.status = QLabel(wordWrap=True, textFormat=Qt.PlainText)
        layout.addWidget(self.status)
        layout.addStretch()
        self.reset.clicked.connect(self.use_default)
        self.role.currentIndexChanged.connect(self.refresh)
        self.choose.clicked.connect(self.pick_font)
        self.apply.clicked.connect(self.save)
        self.reload.clicked.connect(self.load)
        self.refresh()

    def size_preview(self, size):
        # Keep ordinary two-line samples compact. Large fonts can be read by scrolling.
        height = math.ceil(size.height()) + 2 * self.preview.frameWidth()
        self.preview.setFixedHeight(min(max(self.fontMetrics().lineSpacing() * 2 + 12, height), 160))

    def use_default(self):
        key = self.role.currentData()
        if self.before[key] == self.defaults[key]:
            self.edited.pop(key, None)
        else:
            self.edited[key] = None
        self.message = ''
        self.refresh()

    def current_font(self):
        key = self.role.currentData()
        font = QFont()
        value = self.edited.get(key, self.before.get(key, ''))
        if value is None:
            value = self.defaults[key]
        return font if value and font.fromString(value) else None

    def refresh(self):
        key = self.role.currentData()
        font = self.current_font()
        self.description.clear()
        self.preview.clear()
        if font:
            size = (tr('{0} pt', QLocale().toString(font.pointSizeF(), 'g', 5)) if font.pointSizeF() > 0
                    else tr('{0} px', font.pixelSize()))
            self.description.setText(' · '.join(filter(None, (font.family(), font.styleName(), size))))
            fmt = QTextCharFormat()
            fmt.setFont(font)
            self.preview.textCursor().insertText(tr('Deine nächsten Termine\nMontag, 10:30 · 0123456789'), fmt)
        self.choose.setEnabled(bool(font) and key not in self.locked and not self.busy and not self.stale)
        self.reset.setEnabled(self.choose.isEnabled() and self.edited.get(key, self.before.get(key)) not in
                              (None, self.defaults.get(key)))
        self.apply.setEnabled(bool(self.edited) and not self.busy and not self.stale)
        self.reload.setEnabled(not self.busy)
        hints = [self.message] if self.message else []
        if key in self.locked:
            hints.append(tr('Diese Einstellung wird zentral verwaltet.'))
        if self.edited:
            hints.append(tr('Geändert: {0}', ', '.join(tr(ROLES[k]) for k in self.edited)))
        self.status.setText('\n'.join(hints))

    def pick_font(self):
        key = self.role.currentData()
        dialog = QFontDialog(self.current_font(), self)
        dialog.setOption(QFontDialog.DontUseNativeDialog)
        dialog.setWindowTitle(tr(ROLES[key]))
        if dialog.exec():
            value = dialog.selectedFont().toString()
            if value == self.before[key]:
                self.edited.pop(key, None)
            else:
                self.edited[key] = value
            self.message = ''
            self.refresh()
        dialog.deleteLater()

    def showEvent(self, event):
        super().showEvent(event)
        if not self.busy and not self.edited:
            self.load()

    def load(self):
        self.busy = True
        self.refresh()
        self.backend.run(['--fonts'], self.received)

    def save(self):
        if not self.apply.isEnabled():
            return
        self.busy = True
        self.refresh()
        self.backend.run(['--set-fonts'], lambda reply: self.received(reply, saved=True),
                         payload={'before': self.before, 'changes': self.edited, 'defaults': self.defaults})

    def received(self, reply, saved=False):
        self.busy = False
        values = reply.get('values', {})
        defaults = reply.get('defaults')
        if isinstance(values, dict) and isinstance(defaults, dict) and values.keys() == defaults.keys() == ROLES.keys():
            self.before, self.locked = values, set(reply.get('locked', []))
            self.defaults = defaults
            self.edited.clear()
            self.stale = False
            self.message = ''
            if saved:
                self.message = (tr('Schriften übernommen.') if reply.get('notified') else
                                tr('Gespeichert. Bereits geöffnete Anwendungen müssen eventuell neu gestartet werden.'))
        else:
            error = reply.get('error')
            self.stale = error not in ('busy', 'missing')
            self.message = tr({
                'changed': 'Die Einstellungen wurden inzwischen geändert. Lade sie neu.',
                'busy': 'Ein anderes Fenster speichert gerade. Versuche es gleich erneut.',
                'missing': 'Diese Schrift ist nicht mehr installiert. Wähle eine andere.',
                'locked': 'Diese Einstellung wird zentral verwaltet.',
            }.get(error, 'Schriften konnten nicht gespeichert werden.' if saved else 'Schriften konnten nicht geladen werden.'))
        self.refresh()
