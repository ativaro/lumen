"""Display the desktop's toolbar and action-icon preferences."""
from PySide6.QtCore import Qt
from PySide6.QtGui import QIcon
from PySide6.QtWidgets import (QCheckBox, QComboBox, QFormLayout, QHBoxLayout, QLabel,
                               QPushButton, QStyle, QToolButton, QVBoxLayout, QWidget)
from lumen_i18n import tr
from settings_process import SettingsProcess


STYLES = (
    ('NoText', 'Nur Symbole', Qt.ToolButtonIconOnly),
    ('TextOnly', 'Nur Text', Qt.ToolButtonTextOnly),
    ('TextBesideIcon', 'Text neben Symbolen', Qt.ToolButtonTextBesideIcon),
    ('TextUnderIcon', 'Text unter Symbolen', Qt.ToolButtonTextUnderIcon),
)


STYLE_NAMES = {key.casefold(): key for key, _, _ in STYLES}
STYLE_NAMES.update(icononly='NoText', icontextright='TextBesideIcon', icontextbottom='TextUnderIcon')


def canonical(value):
    return STYLE_NAMES.get(value.casefold(), value)


class ToolbarSettings(QWidget):
    def __init__(self, parent):
        super().__init__(parent)
        self.backend = SettingsProcess(self, 'lumen-app-style')
        self.before = {}
        self.locked = set()
        self.busy = self.stale = False
        self.fields = {}
        self.samples = {}
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        form = QFormLayout()
        form.setRowWrapPolicy(QFormLayout.WrapLongRows)
        form.setFieldGrowthPolicy(QFormLayout.AllNonFixedFieldsGrow)
        layout.addLayout(form)
        for key, label in [('main', 'Hauptsymbolleiste'), ('secondary', 'Weitere Symbolleisten')]:
            combo = QComboBox()
            combo.setAccessibleName(tr(label))
            combo.setSizeAdjustPolicy(QComboBox.AdjustToMinimumContentsLengthWithIcon)
            for value, title, _ in STYLES:
                combo.addItem(tr(title), value)
            form.addRow(tr(label), combo)
            sample = QToolButton()
            sample.setText(tr('Öffnen'))
            sample.setIcon(QIcon.fromTheme('document-open', self.style().standardIcon(QStyle.SP_DialogOpenButton)))
            sample.setAccessibleName(tr('Vorschau: {0}', tr(label)))
            sample.setFocusPolicy(Qt.NoFocus)
            sample.setAttribute(Qt.WA_TransparentForMouseEvents)
            form.addRow(tr('Vorschau'), sample)
            self.fields[key], self.samples[key] = combo, sample
            combo.currentIndexChanged.connect(self.refresh)
        for key, label in [('buttons', 'Symbole auf Schaltflächen'), ('menus', 'Symbole in Menüs')]:
            check = QCheckBox(tr(label))
            layout.addWidget(check)
            self.fields[key] = check
            check.toggled.connect(self.refresh)
        actions = QHBoxLayout()
        self.apply = QPushButton(tr('Übernehmen'))
        self.apply.setObjectName('primary')
        self.reload = QPushButton(tr('Neu laden'))
        for widget in (self.apply, self.reload):
            widget.setAutoDefault(False)
            actions.addWidget(widget)
        actions.addStretch()
        layout.addLayout(actions)
        self.status = QLabel(wordWrap=True)
        self.status.setTextFormat(Qt.PlainText)
        layout.addWidget(self.status)
        layout.addStretch()
        self.apply.clicked.connect(self.save)
        self.reload.clicked.connect(self.load)
        self.refresh()

    def changes(self):
        result = {}
        for key, previous in self.before.items():
            field = self.fields[key]
            current = field.currentData() if key in self.samples else field.isChecked()
            if current != (canonical(previous) if key in self.samples else previous):
                result[key] = current
        return result

    def refresh(self):
        for key, field in self.fields.items():
            field.setEnabled(bool(self.before) and not self.busy and not self.stale and key not in self.locked)
            if key in self.samples:
                style = next((style for value, _, style in STYLES if value == field.currentData()), Qt.ToolButtonIconOnly)
                self.samples[key].setToolButtonStyle(style)
        self.apply.setEnabled(not self.busy and not self.stale and bool(self.changes()))
        self.reload.setEnabled(not self.busy)

    def showEvent(self, event):
        super().showEvent(event)
        if not self.busy and not self.changes():
            self.load()

    def load(self):
        self.busy = True
        self.refresh()
        self.backend.run(['--toolbars'], self.received)

    def received(self, reply, saved=False):
        values = reply.get('values', {})
        if set(values) == self.fields.keys():
            self.before = values
            self.locked = set(reply['locked'])
            for key, value in values.items():
                field = self.fields[key]
                field.setToolTip(tr('Diese Einstellung wird zentral verwaltet.') if key in self.locked else '')
                if key in self.samples:
                    if field.count() > len(STYLES):
                        field.removeItem(len(STYLES))
                    value = canonical(value)
                    if field.findData(value) < 0:
                        field.addItem(tr('Eigene Vorgabe ({0})', value), value)
                    field.setCurrentIndex(field.findData(value))
                else:
                    field.setChecked(value)
            self.stale = False
            message = tr('Diese Einstellung wird zentral verwaltet.') if self.locked else ''
            if saved:
                message = (tr('Symbolleisten übernommen.') if reply.get('notified') else
                           tr('Gespeichert. Bereits geöffnete Anwendungen müssen eventuell neu gestartet werden.'))
        else:
            self.stale = reply.get('error') != 'busy'
            message = tr({
                'changed': 'Die Einstellungen wurden inzwischen geändert. Lade sie neu.',
                'locked': 'Diese Einstellung wird zentral verwaltet.',
                'busy': 'Ein anderes Fenster speichert gerade. Versuche es gleich erneut.',
            }.get(reply.get('error'), 'Symbolleisten konnten nicht gespeichert werden.' if saved else 'Symbolleisten konnten nicht geladen werden.'))
        self.status.setText(message)
        self.busy = False
        self.refresh()

    def save(self):
        if not self.apply.isEnabled():
            return
        self.busy = True
        self.refresh()
        self.backend.run(['--set-toolbars'], lambda reply: self.received(reply, saved=True),
                         payload={'before': self.before, 'changes': self.changes()})
