"""Create a personal palette from the selected desktop color scheme."""
from PySide6.QtCore import Qt
from PySide6.QtGui import QColor, QIcon, QPixmap
from PySide6.QtWidgets import (QColorDialog, QDialog, QDialogButtonBox, QFormLayout, QLabel,
                               QLineEdit, QPushButton, QVBoxLayout)
from lumen_i18n import tr
from settings_process import SettingsProcess


def text_contrast(foreground, background):
    def luminance(color):
        rgb = QColor(color).getRgbF()[:3]
        linear = [v / 12.92 if v <= 0.04045 else ((v + 0.055) / 1.055) ** 2.4 for v in rgb]
        return sum(w * v for w, v in zip((0.2126, 0.7152, 0.0722), linear))
    dark, light = sorted((luminance(foreground), luminance(background)))
    return (light + 0.05) / (dark + 0.05)


def scheme_error(code):
    return tr({
        'exists': 'Unter diesem Namen ist bereits ein Farbschema installiert.',
        'name': 'Wähle einen anderen Namen ohne Pfad- oder Steuerzeichen.',
        'format': 'Diese Datei enthält kein unterstütztes Farbschema.',
        'read': 'Die ausgewählte Datei konnte nicht gelesen werden.',
        'changed': 'Die Farben wurden inzwischen geändert. Lade sie neu.',
        'protected': 'Dieses Farbschema wird verwendet oder gehört zum System.',
        'destination-changed': 'Die Zieldatei hat sich geändert. Wähle sie erneut aus.',
        'library-path': 'Wähle einen Speicherort außerhalb der installierten Farbschemata.',
        'locked': 'Diese Einstellung wird zentral verwaltet.',
        'busy': 'Ein anderes Fenster speichert gerade. Versuche es gleich erneut.',
        'missing': 'Das Farbschema wurde entfernt. Lade die Liste neu.',
    }.get(code, 'Das Farbschema konnte nicht gespeichert werden.'))


class ColorVariant(QDialog):
    def __init__(self, parent, base, palette):
        super().__init__(parent)
        self.setWindowTitle(tr('Farbvariante erstellen'))
        self.backend = SettingsProcess(self, 'lumen-colors')
        self.base = {key: base[key] for key in ('scheme', 'file')}
        self.original = dict(palette)
        self.colors = dict(palette)
        self.created = None
        layout = QVBoxLayout(self)
        form = QFormLayout()
        form.setRowWrapPolicy(QFormLayout.WrapLongRows)
        self.name = QLineEdit()
        self.name.setMaxLength(120)
        self.name.setText(tr('{0} – Eigene Variante', parent.scheme.currentText()))
        self.name.selectAll()
        form.addRow(tr('Name'), self.name)
        self.swatches = {}
        for role, label in (('window', 'Fensterhintergrund'), ('text', 'Fenstertext'),
                            ('selection', 'Auswahlhintergrund'), ('selectedText', 'Ausgewählter Text')):
            color = QPushButton(self.colors[role].upper())
            color.setAccessibleName(tr(label))
            color.clicked.connect(lambda _, key=role: self.pick(key))
            self.swatches[role] = color
            form.addRow(tr(label), color)
        layout.addLayout(form)
        self.sample = QLabel(textFormat=Qt.PlainText, wordWrap=True)
        self.selected = QLabel(tr('Ausgewählter Text'), textFormat=Qt.PlainText)
        layout.addWidget(self.sample)
        layout.addWidget(self.selected, 0, Qt.AlignLeft)
        self.feedback = QLabel(textFormat=Qt.PlainText, wordWrap=True)
        layout.addWidget(self.feedback)
        self.buttons = QDialogButtonBox(QDialogButtonBox.Save | QDialogButtonBox.Cancel)
        self.save = self.buttons.button(QDialogButtonBox.Save)
        self.save.setText(tr('Variante speichern'))
        self.buttons.rejected.connect(self.reject)
        self.buttons.accepted.connect(self.submit)
        layout.addWidget(self.buttons)
        self.name.textChanged.connect(self.refresh)
        self.refresh()

    def pick(self, key):
        button = self.swatches[key]
        value = QColorDialog.getColor(QColor(self.colors[key]), self, button.accessibleName())
        if value.isValid():
            self.colors[key] = value.name()
            button.setText(value.name().upper())
            self.refresh()

    def refresh(self):
        self.sample.setText(self.name.text().strip() or tr('Farbvorschau'))
        for widget, fg, bg in ((self.sample, 'text', 'window'), (self.selected, 'selectedText', 'selection')):
            widget.setStyleSheet(f'color: {self.colors[fg]}; background-color: {self.colors[bg]}; padding: 4px 8px')
        for role, button in self.swatches.items():
            chip = QPixmap(button.iconSize())
            chip.fill(QColor(self.colors[role]))
            button.setIcon(QIcon(chip))
        warnings = []
        if text_contrast(self.colors['text'], self.colors['window']) < 4.5:
            warnings.append(tr('Der Fenstertext hat wenig Kontrast.'))
        if text_contrast(self.colors['selectedText'], self.colors['selection']) < 4.5:
            warnings.append(tr('Der ausgewählte Text hat wenig Kontrast.'))
        self.show_feedback(' '.join(warnings))
        self.save.setEnabled(bool(self.name.text().strip()) and self.backend.job is None)

    def show_feedback(self, message):
        self.feedback.setText(message)
        self.feedback.setVisible(bool(message))
        if self.isVisible():
            layout = self.layout()
            layout.activate()
            required = layout.totalHeightForWidth(self.width())
            if required > self.height():
                self.resize(self.width(), required)

    def submit(self):
        if not self.save.isEnabled():
            return
        self.setEnabled(False)
        def done(reply):
            self.setEnabled(True)
            self.created = reply.get('scheme')
            if self.created:
                self.accept()
            else:
                self.refresh()
                self.show_feedback(scheme_error(reply.get('error')))
                self.name.setFocus()
        changes = {k: v for k, v in self.colors.items() if v != self.original[k]}
        self.backend.run(['--scheme-variant'], done,
                         payload={**self.base, 'name': self.name.text().strip(), 'colors': changes})
