"""Detailed color scheme editor for the active Lumen settings window."""
from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QColor, QIcon, QPalette, QPixmap
from PySide6.QtWidgets import (QColorDialog, QComboBox, QDialog, QDialogButtonBox, QDoubleSpinBox,
                               QFormLayout, QHBoxLayout, QLabel, QLineEdit, QPushButton, QStackedWidget,
                               QTreeWidget, QTreeWidgetItem, QVBoxLayout)
from lumen_i18n import tr
from settings_color_variant import scheme_error, text_contrast
from settings_process import SettingsProcess


SETS = {'View': 'Inhaltsflächen', 'Window': 'Fenster', 'Button': 'Schaltflächen', 'Selection': 'Auswahl',
        'Tooltip': 'Kurzhinweise', 'Complementary': 'Ergänzende Flächen', 'Header': 'Kopfzeilen'}
ROLES = {'BackgroundNormal': 'Hintergrund', 'BackgroundAlternate': 'Alternativer Hintergrund',
         'ForegroundNormal': 'Text', 'ForegroundInactive': 'Inaktiver Text', 'ForegroundActive': 'Aktiver Text',
         'ForegroundLink': 'Link', 'ForegroundVisited': 'Besuchter Link', 'ForegroundNegative': 'Negativer Wert',
         'ForegroundNeutral': 'Neutraler Wert', 'ForegroundPositive': 'Positiver Wert',
         'DecorationFocus': 'Tastaturfokus', 'DecorationHover': 'Mauskontakt'}
TITLES = {'activeBackground': 'Aktiver Hintergrund', 'activeForeground': 'Aktiver Titeltext',
          'activeBlend': 'Aktive Überblendung', 'inactiveBackground': 'Inaktiver Hintergrund',
          'inactiveForeground': 'Inaktiver Titeltext', 'inactiveBlend': 'Inaktive Überblendung'}
EFFECTS = {'IntensityEffect': 'Helligkeitseffekt', 'IntensityAmount': 'Stärke der Helligkeitsänderung',
           'ColorEffect': 'Farbeffekt', 'ColorAmount': 'Stärke des Farbeffekts', 'Color': 'Effektfarbe',
           'ContrastEffect': 'Kontrasteffekt', 'ContrastAmount': 'Stärke des Kontrasteffekts'}
INACTIVE = {'Enable': 'Effekte anwenden', 'ChangeSelectionColor': 'Auswahlfarbe anpassen', **EFFECTS}
GENERAL = {'shadeSortColumn': 'Sortierte Spalte schattieren', 'TitlebarIsAccentColored': 'Titelleiste in Akzentfarbe',
           'TintFactor': 'Tönung mit Akzentfarbe'}
FRAME = {'frameContrast': 'Rahmenkontrast', 'contrast': 'Rahmenkontrast für ältere Programme'}
MODES = {'IntensityEffect': ('Ohne Effekt', 'Schattieren', 'Abdunkeln', 'Aufhellen'),
         'ColorEffect': ('Ohne Effekt', 'Entsättigen', 'Überblenden', 'Einfärben'),
         'ContrastEffect': ('Ohne Effekt', 'Überblenden', 'Einfärben')}
FLAGS = ('Enable', 'ChangeSelectionColor', 'shadeSortColumn', 'TitlebarIsAccentColored')


def color(value):
    if value and ',' in value:
        try:
            parts = [int(part) for part in value.split(',')]
            if 3 <= len(parts) <= 4 and all(0 <= n <= 255 for n in parts):
                return QColor(*parts)
        except ValueError:
            pass
    return QColor(value or '')


def chip(value):
    pix = QPixmap(20, 16)
    pix.fill(value)
    return QIcon(pix)


class PaletteEditor(QDialog):
    def __init__(self, parent, base, entries):
        super().__init__(parent)
        self.setWindowTitle(tr('Farbschema bearbeiten'))
        # New dialogs can inherit the just-applied system colors while Settings is still
        # using its Panorama theme. Keep controls legible outside the editable sample.
        palette = parent.palette()
        ink = palette.color(QPalette.WindowText).name()
        surface = palette.color(QPalette.Base).name()
        window = palette.color(QPalette.Window).name()
        accent = palette.color(QPalette.Highlight).name()
        on_accent = palette.color(QPalette.HighlightedText).name()
        muted = palette.color(QPalette.Disabled, QPalette.Text).name()
        button = palette.color(QPalette.Button).name()
        self.setPalette(palette)
        self.setStyleSheet(f'QDialog, QLabel {{background-color:{window};color:{ink};}}'
                           f'QLineEdit, QComboBox, QDoubleSpinBox, QTreeWidget, QHeaderView::section '
                           f'{{background-color:{surface};color:{ink};}}'
                           f'QPushButton {{background-color:{button};color:{ink};}}'
                           f'QPushButton:disabled {{color:{muted};}}'
                           f'QTreeWidget::item:selected {{background-color:{accent};color:{on_accent};}}')

        self.base, self.entries = base, entries
        self.changes = {}
        self.created = None
        self.updating = False
        self.backend = SettingsProcess(self, 'lumen-colors')
        self.sampler = SettingsProcess(self, 'lumen-colors')
        self.pending_sample = QTimer(self, singleShot=True, interval=100)
        self.pending_sample.timeout.connect(self.sample)
        self.effective = {}
        layout = QVBoxLayout(self)
        layout.setContentsMargins(24, 20, 24, 20)
        layout.setSpacing(10)
        form = QFormLayout()
        self.name = QLineEdit(base['scheme'] if base.get('removal') else tr('{0} – Eigene Variante', base['scheme']))
        self.name.setMaxLength(150)
        form.addRow(tr('Name'), self.name)
        self.group = QComboBox()
        self.fields = {}
        for key, label in SETS.items():
            self.add_group('Colors:' + key, label, ROLES)
        for key, label in SETS.items():
            nested = 'Colors:' + key + '][Inactive'
            if key == 'Header' or nested in entries:
                self.add_group(nested, tr('{0} (inaktiv)', tr(label)), ROLES, translated=True)
        for group, label, fields in [('WM', 'Fenstertitel', TITLES), ('ColorEffects:Inactive', 'Inaktive Fenster', INACTIVE),
                                     ('ColorEffects:Disabled', 'Deaktivierte Elemente', EFFECTS),
                                     ('General', 'Akzent und Spalten', GENERAL), ('KDE', 'Fensterrahmen', FRAME)]:
            self.add_group(group, label, fields)
        form.addRow(tr('Bereich'), self.group)
        layout.addLayout(form)
        self.roles = QTreeWidget()
        self.roles.setRootIsDecorated(False)
        self.roles.setUniformRowHeights(True)
        self.roles.setAllColumnsShowFocus(True)
        self.roles.setHeaderLabels([tr('Eigenschaft'), tr('Wert')])
        self.roles.setAccessibleName(tr('Eigenschaften des Farbschemas'))
        layout.addWidget(self.roles, 1)
        row = QHBoxLayout()
        self.field = QStackedWidget()
        self.pick = QPushButton(tr('Farbe wählen …'))
        self.choice = QComboBox()
        self.number = QDoubleSpinBox()
        self.number.setKeyboardTracking(False)
        self.number.setSpecialValueText(tr('Standard'))
        for widget in (self.pick, self.choice, self.number):
            self.field.addWidget(widget)
        self.standard = QPushButton(tr('Standard verwenden'))
        row.addWidget(self.field, 1)
        row.addWidget(self.standard)
        layout.addLayout(row)
        self.preview = QLabel(textFormat=Qt.PlainText, wordWrap=True)
        self.preview.setMargin(10)
        self.preview.setAccessibleName(tr('Farbvorschau'))
        layout.addWidget(self.preview)
        self.status = QLabel(textFormat=Qt.PlainText, wordWrap=True)
        layout.addWidget(self.status)
        self.buttons = QDialogButtonBox(QDialogButtonBox.Save | QDialogButtonBox.Cancel)
        self.save = self.buttons.button(QDialogButtonBox.Save)
        layout.addWidget(self.buttons)
        self.buttons.accepted.connect(self.submit)
        self.buttons.rejected.connect(self.reject)
        self.name.textChanged.connect(self.save_state)
        self.group.currentIndexChanged.connect(self.section)
        self.roles.currentItemChanged.connect(self.select)
        self.roles.itemActivated.connect(lambda: self.field.currentWidget().click()
                                        if self.field.currentWidget() == self.pick else self.field.currentWidget().setFocus())
        self.pick.clicked.connect(self.pick_color)
        self.standard.clicked.connect(lambda: self.change(None))
        self.choice.activated.connect(lambda: self.change(self.choice.currentData()))
        self.number.valueChanged.connect(self.change_number)
        self.resize(520, 520)
        self.section()

    def add_group(self, group, label, fields, translated=False):
        self.group.addItem(label if translated else tr(label), group)
        self.fields[group] = fields

    def value(self, key):
        group = self.group.currentData()
        return self.changes.get(group, {}).get(key, self.entries.get(group, {}).get(key))

    def describe(self, key, value):
        if value is None:
            return tr('Standard')
        if key in MODES and value.isdecimal() and int(value) < len(MODES[key]):
            return tr(MODES[key][int(value)])
        if key in FLAGS:
            return tr('Ein') if value.lower() in ('true', '1', 'yes', 'on') else tr('Aus')
        if key in ROLES or key in TITLES or key == 'Color':
            rgb = color(value)
            if rgb.isValid():
                return rgb.name(QColor.HexRgb if rgb.alpha() == 255 else QColor.HexArgb).upper()
        return value

    def paint_row(self, item):
        key = item.data(0, Qt.UserRole)
        value = self.value(key)
        item.setText(1, self.describe(key, value))
        rgb = color(value) if key in ROLES or key in TITLES or key == 'Color' else QColor()
        item.setIcon(1, chip(rgb) if rgb.isValid() else QIcon())

    def section(self):
        self.roles.clear()
        self.effective = {}
        for key, label in self.fields[self.group.currentData()].items():
            item = QTreeWidgetItem(self.roles, [tr(label)])
            item.setData(0, Qt.UserRole, key)
            self.paint_row(item)
        self.roles.resizeColumnToContents(0)
        self.roles.setCurrentItem(self.roles.topLevelItem(0))
        self.pending_sample.start()

    def select(self):
        item = self.roles.currentItem()
        if not item:
            return
        key = item.data(0, Qt.UserRole)
        value = self.value(key)
        self.updating = True
        if key in ROLES or key in TITLES or key == 'Color':
            self.field.setCurrentWidget(self.pick)
        elif key in MODES or key in FLAGS:
            self.field.setCurrentWidget(self.choice)
            self.choice.clear()
            self.choice.addItem(tr('Standard'), None)
            options = [('false', 'Aus'), ('true', 'Ein')] if key in FLAGS else enumerate(MODES[key])
            for code, label in options:
                self.choice.addItem(tr(label), str(code))
            self.choice.setCurrentIndex(max(0, self.choice.findData(value)))
        else:
            self.field.setCurrentWidget(self.number)
            step = 1 if key == 'contrast' else 0.025
            self.numeric_minimum = -1 if key in ('IntensityAmount', 'ColorAmount') else 0
            self.number.setDecimals(0 if key == 'contrast' else 3)
            self.number.setRange(self.numeric_minimum - step, 10 if key == 'contrast' else 1)
            self.number.setSingleStep(step)
            try:
                self.number.setValue(float(value) if value is not None else self.number.minimum())
            except ValueError:
                self.number.setValue(self.number.minimum())
        self.updating = False
        self.field.currentWidget().setAccessibleName(item.text(0))
        self.standard.setEnabled(value is not None)
        self.paint_preview()
        self.save_state()

    def change_number(self, value):
        if not self.updating:
            self.change(None if value < self.numeric_minimum else format(value, '.6g'))

    def change(self, value):
        item = self.roles.currentItem()
        if self.updating or item is None:
            return
        group, key = self.group.currentData(), item.data(0, Qt.UserRole)
        fields = self.changes.setdefault(group, {})
        if value == self.entries.get(group, {}).get(key):
            fields.pop(key, None)
        else:
            fields[key] = value
        if not fields:
            del self.changes[group]
        self.paint_row(item)
        self.select()
        self.pending_sample.start()

    def pick_color(self):
        key = self.roles.currentItem().data(0, Qt.UserRole)
        initial = color(self.value(key) or self.effective.get(key))
        selected = QColorDialog.getColor(initial if initial.isValid() else Qt.white, self, tr('Farbe wählen …'),
                                        QColorDialog.ShowAlphaChannel)
        if selected.isValid():
            parts = selected.getRgb()
            self.change(','.join(map(str, parts if parts[3] != 255 else parts[:3])))

    def sample(self):
        group = self.group.currentData()
        area = group.split(':', 1)[1].split(']')[0] if group.startswith('Colors:') else 'Window'
        state = 'inactive' if 'Inactive' in group else 'disabled' if 'Disabled' in group else 'active'
        request = {**self.base, 'changes': self.changes, 'set': area, 'state': state}
        def ready(reply):
            if self.group.currentData() == group:
                self.effective = reply.get('colors', {})
                self.paint_preview()
        self.sampler.run(['--scheme-edit-preview'], ready, payload=request)

    def paint_preview(self):
        item = self.roles.currentItem()
        if not item:
            return
        group, key = self.group.currentData(), item.data(0, Qt.UserRole)
        if group.startswith('Colors:'):
            pair = (key if key.startswith('Background') else 'BackgroundNormal',
                    key if key.startswith('Foreground') else 'ForegroundNormal')
        else:
            pair = ('BackgroundNormal', 'ForegroundNormal')
        bg, fg = [color(self.effective.get(k)) for k in pair]
        if group == 'WM':
            prefix = 'inactive' if key.startswith('inactive') else 'active'
            bg, fg = [color(self.value(prefix + suffix)) for suffix in ('Background', 'Foreground')]
        if not (bg.isValid() and fg.isValid()):
            self.preview.setStyleSheet('')
            self.preview.setText(tr('Vorschau nicht verfügbar.') if self.effective or group == 'WM' else '')
            return
        border = color(self.effective.get(key)) if key.startswith('Decoration') else QColor()
        frame = f'border: 2px solid {border.name()};' if border.isValid() else ''
        self.preview.setStyleSheet(f'background-color:{bg.name()};color:{fg.name()};{frame}')
        self.preview.setText(tr('Farbvorschau') + ' · ' + self.group.currentText())
        low_contrast = text_contrast(fg.name(), bg.name()) < 4.5
        self.preview.setAccessibleDescription(tr('Der Text in der Vorschau hat wenig Kontrast.') if low_contrast else '')
        self.preview.setToolTip(self.preview.accessibleDescription())

    def save_state(self):
        name = self.name.text().strip()
        same = name == self.base['scheme']
        self.save.setText(tr('Änderungen speichern') if same else tr('Kopie speichern'))
        self.save.setEnabled(bool(name and (not same or self.base.get('removal') and self.changes)))
        self.status.setText(tr('Unter einem neuen Namen als Kopie speichern.') if same and self.base.get('removal')
                            else tr('Die Kopie erscheint in der Auswahl der Farbschemata.'))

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
                self.status.setText(scheme_error(reply.get('error')))
        self.backend.run(['--scheme-edit'], done, payload={**self.base, 'name': self.name.text().strip(),
                                                          'changes': self.changes})
