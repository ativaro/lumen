"""Edit the appearance of window-manager title bars."""
from PySide6.QtCore import Qt
from PySide6.QtWidgets import (QCheckBox, QComboBox, QDialog, QDialogButtonBox, QFormLayout,
                               QHBoxLayout, QLabel, QListWidget, QMenu, QPushButton,
                               QToolButton, QVBoxLayout, QWidget)

from lumen_i18n import tr
from settings_process import SettingsProcess


BORDERS = {'Auto': 'Vom Design vorgegeben', 'None': 'Ohne Rand', 'NoSides': 'Ohne Seitenränder',
           'Tiny': 'Sehr schmal', 'Normal': 'Normal', 'Large': 'Breit', 'VeryLarge': 'Sehr breit',
           'Huge': 'Extrabreit', 'VeryHuge': 'Besonders breit', 'Oversized': 'Maximale Breite'}
BUTTONS = {'M': 'Fenstermenü', 'N': 'Anwendungsmenü', 'S': 'Auf allen Arbeitsflächen',
           'H': 'Kontexthilfe', 'I': 'Minimieren', 'A': 'Maximieren', 'X': 'Schließen',
           'F': 'Im Vordergrund halten', 'B': 'Im Hintergrund halten',
           'E': 'Vor Bildschirmaufnahmen verbergen', '_': 'Abstand'}


def button_name(code):
    return tr(BUTTONS[code]) if code in BUTTONS else tr('Eigener Knopf ({0})', code)


class ButtonLayout(QDialog):
    def __init__(self, parent, sides, capture):
        super().__init__(parent)
        self.sides = [list(side) for side in sides]
        self.capture = capture
        self.setWindowTitle(tr('Knöpfe anordnen'))
        layout = QVBoxLayout(self)
        self.side = QComboBox()
        self.side.addItems([tr('Links vom Fenstertitel'), tr('Rechts vom Fenstertitel')])
        self.side.setAccessibleName(tr('Seite der Titelleiste'))
        layout.addWidget(self.side)
        self.items = QListWidget()
        self.items.setAccessibleName(tr('Reihenfolge der Knöpfe'))
        layout.addWidget(self.items)
        bar = QHBoxLayout()
        self.add = QToolButton()
        self.add.setText(tr('Hinzufügen'))
        self.add.setPopupMode(QToolButton.InstantPopup)
        self.menu = QMenu(self.add)
        self.add.setMenu(self.menu)
        bar.addWidget(self.add)
        self.moves = []
        for title, action in [('Nach links', self.move_left), ('Nach rechts', self.move_right),
                              ('Entfernen', self.remove)]:
            control = QPushButton(tr(title))
            control.clicked.connect(action)
            bar.addWidget(control)
            self.moves.append(control)
        layout.addLayout(bar)
        self.swap = QPushButton(tr('Auf die andere Seite verschieben'))
        self.swap.clicked.connect(self.switch_side)
        layout.addWidget(self.swap, 0, Qt.AlignLeft)
        buttons = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)
        self.side.currentIndexChanged.connect(lambda: self.populate())
        self.items.currentRowChanged.connect(self.controls)
        self.populate()

    def populate(self, row=0):
        side = self.sides[self.side.currentIndex()]
        self.items.clear()
        self.items.addItems([button_name(code) for code in side])
        self.items.setCurrentRow(min(row, len(side) - 1))
        self.menu.clear()
        for code in BUTTONS:
            if code == 'E' and not self.capture:
                continue
            if code != '_' and any(code in group for group in self.sides):
                continue
            self.menu.addAction(button_name(code), lambda checked=False, c=code: self.append(c))
        self.controls(self.items.currentRow())

    def controls(self, row):
        self.moves[0].setEnabled(row > 0)
        self.moves[1].setEnabled(0 <= row < self.items.count() - 1)
        self.moves[2].setEnabled(row >= 0)
        self.swap.setEnabled(row >= 0)

    def append(self, code):
        side = self.sides[self.side.currentIndex()]
        side.append(code)
        self.populate(len(side) - 1)

    def move(self, distance):
        side = self.sides[self.side.currentIndex()]
        row = self.items.currentRow()
        if 0 <= row < len(side) and 0 <= row + distance < len(side):
            side.insert(row + distance, side.pop(row))
            self.populate(row + distance)

    def move_left(self):
        self.move(-1)

    def move_right(self):
        self.move(1)

    def switch_side(self):
        row = self.items.currentRow()
        if row < 0:
            return
        side = self.side.currentIndex()
        self.sides[1 - side].append(self.sides[side].pop(row))
        self.side.setCurrentIndex(1 - side)
        self.items.setCurrentRow(self.items.count() - 1)

    def remove(self):
        row = self.items.currentRow()
        if row >= 0:
            self.sides[self.side.currentIndex()].pop(row)
            self.populate(row)


class WindowFrames(QWidget):
    def __init__(self, parent):
        super().__init__(parent)
        self.worker = SettingsProcess(self, 'lumen-app-style')
        self.before = {}
        self.locked = set()
        self.busy = self.stale = self.capture = False
        self.buttons = ['', '']
        self.style_box = QComboBox()
        self.border = QComboBox()
        self.fields = {'style': self.style_box, 'border': self.border}
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        form = QFormLayout()
        form.setFieldGrowthPolicy(QFormLayout.AllNonFixedFieldsGrow)
        form.setRowWrapPolicy(QFormLayout.WrapLongRows)
        layout.addLayout(form)
        for box, label in [(self.style_box, 'Rahmendesign'), (self.border, 'Randbreite')]:
            box.setAccessibleName(tr(label))
            box.setSizeAdjustPolicy(QComboBox.AdjustToMinimumContentsLengthWithIcon)
            form.addRow(tr(label), box)
            box.currentIndexChanged.connect(self.refresh)
        for key, label in [('tips', 'Hinweise zu Titelleistenknöpfen anzeigen'),
                           ('closeOnMenu', 'Doppelklick auf das Fenstermenü schließt das Fenster')]:
            check = QCheckBox(tr(label))
            layout.addWidget(check)
            self.fields[key] = check
            check.toggled.connect(self.refresh)
        heading = QLabel(tr('Titelleistenknöpfe'))
        heading.setObjectName('sectionTitle')
        layout.addWidget(heading)
        self.summary = QLabel(wordWrap=True)
        self.summary.setTextFormat(Qt.PlainText)
        layout.addWidget(self.summary)
        self.edit = QPushButton(tr('Knöpfe anordnen …'))
        self.fields['buttons'] = self.edit
        layout.addWidget(self.edit, 0, Qt.AlignLeft)
        self.edit.clicked.connect(self.edit_layout)
        controls = QHBoxLayout()
        self.apply = QPushButton(tr('Übernehmen'))
        self.apply.setObjectName('primary')
        self.reload = QPushButton(tr('Neu laden'))
        for widget in (self.apply, self.reload):
            widget.setAutoDefault(False)
            controls.addWidget(widget)
        controls.addStretch()
        layout.addLayout(controls)
        self.status = QLabel(wordWrap=True)
        self.status.setTextFormat(Qt.PlainText)
        layout.addWidget(self.status)
        layout.addStretch()
        self.apply.clicked.connect(self.save)
        self.reload.clicked.connect(self.load)
        self.refresh()

    def changes(self):
        values = {'style': self.style_box.currentData(), 'border': self.border.currentData(),
                  'buttons': self.buttons, 'tips': self.fields['tips'].isChecked(),
                  'closeOnMenu': self.fields['closeOnMenu'].isChecked()}
        return {key: value for key, value in values.items() if key in self.before and value != self.before[key]}

    def refresh(self):
        for key, field in self.fields.items():
            field.setEnabled(bool(self.before) and not self.busy and not self.stale and key not in self.locked)
        self.apply.setEnabled(not self.busy and not self.stale and bool(self.changes()))
        self.reload.setEnabled(not self.busy)

    def showEvent(self, event):
        super().showEvent(event)
        if not self.busy and not self.changes():
            self.load()

    def load(self):
        self.busy = True
        self.refresh()
        self.worker.run(['--frames'], self.received)

    def set_buttons(self, buttons):
        self.buttons = buttons
        names = [' · '.join(button_name(c) for c in side) or tr('Keine') for side in buttons]
        self.summary.setText(tr('Links: {0}', names[0]) + '\n' + tr('Rechts: {0}', names[1]))
        self.refresh()

    def edit_layout(self):
        dialog = ButtonLayout(self, self.buttons, self.capture)
        if dialog.exec() == QDialog.Accepted:
            self.set_buttons([''.join(side) for side in dialog.sides])
        dialog.deleteLater()

    def received(self, reply, saved=False):
        values = reply.get('values', {})
        if set(values) == self.fields.keys():
            self.before = values
            self.locked = set(reply['locked'])
            self.capture = reply['captureButton']
            self.style_box.clear()
            for item in sorted(reply['themes'], key=lambda row: row['name'].casefold()):
                self.style_box.addItem(item['name'], item['id'])
            self.border.clear()
            for key, title in BORDERS.items():
                self.border.addItem(tr(title), key)
            for key, box in [('style', self.style_box), ('border', self.border)]:
                value = values[key]
                index = next((i for i in range(box.count()) if box.itemData(i) == value), -1)
                if index < 0:
                    name = (value['theme'] or value['library']) if key == 'style' else value
                    index = box.count()
                    box.addItem(tr('Eigene Vorgabe ({0})', name), value)
                box.setCurrentIndex(index)
            for key in ('tips', 'closeOnMenu'):
                self.fields[key].setChecked(values[key])
            self.set_buttons(values['buttons'])
            for key, field in self.fields.items():
                field.setToolTip(tr('Diese Einstellung wird zentral verwaltet.') if key in self.locked else '')
            self.stale = False
            message = tr('Diese Einstellung wird zentral verwaltet.') if self.locked else ''
            if saved:
                message = tr('Fensterrahmen übernommen.') if reply.get('notified') else tr('Gespeichert. Die Änderungen gelten ab der nächsten Anmeldung.')
        else:
            self.stale = reply.get('error') != 'busy'
            message = tr({'changed': 'Die Einstellungen wurden inzwischen geändert. Lade sie neu.',
                          'locked': 'Diese Einstellung wird zentral verwaltet.',
                          'missing': 'Das ausgewählte Design ist nicht mehr installiert.',
                          'busy': 'Ein anderes Fenster speichert gerade. Versuche es gleich erneut.',
                          }.get(reply.get('error'), 'Fensterrahmen konnten nicht gespeichert werden.' if saved
                                else 'Fensterrahmen konnten nicht geladen werden.'))
        self.busy = False
        self.status.setText(message)
        self.refresh()

    def save(self):
        if not self.apply.isEnabled():
            return
        self.busy = True
        self.refresh()
        self.worker.run(['--set-frames'], lambda reply: self.received(reply, saved=True),
                        payload={'before': self.before, 'changes': self.changes()})
