"""Choose the displays used by the desktop with the shared timed preview."""
import json

from PySide6.QtCore import Qt
from PySide6.QtGui import QGuiApplication
from PySide6.QtWidgets import QHBoxLayout, QListWidget, QListWidgetItem, QPushButton, QVBoxLayout

from desktop_design import PAGE_MARGIN
from lumen_i18n import tr
from settings_display_preview import GuardedDisplayDialog
from settings_displays import DisplayCells


class DisplayActivation(GuardedDisplayDialog):
    def __init__(self, rows, selected, stamp, parent):
        super().__init__(tr('Aktive Bildschirme'), parent)
        self.stamp = stamp
        self.original = {row['key'] for row in rows if row['enabled']}
        self.layout().setContentsMargins(PAGE_MARGIN, PAGE_MARGIN, PAGE_MARGIN, PAGE_MARGIN)
        layout = QVBoxLayout(self.controls)
        layout.setContentsMargins(0, 0, 0, 0)
        self.displays = QListWidget()
        self.displays.setAccessibleName(tr('Aktive Bildschirme'))
        self.displays.setItemDelegate(DisplayCells(self.displays))
        layout.addWidget(self.displays)
        models = {screen.name(): screen.model().strip() for screen in QGuiApplication.screens()}
        for row in rows:
            name = row['name']
            model = models.get(name)
            item = QListWidgetItem(f'{model} · {name}' if model and model != name else name, self.displays)
            item.setToolTip(item.text())
            item.setData(Qt.UserRole, row['key'])
            item.setCheckState(Qt.Checked if row['enabled'] else Qt.Unchecked)
            if not row['canSwitch']:
                item.setFlags(item.flags() & ~Qt.ItemIsUserCheckable)
                item.setToolTip(tr('Dieser Bildschirm kann in dieser Sitzung nicht umgeschaltet werden.'))
            if row['key'] == selected:
                self.displays.setCurrentItem(item)
        visible_rows = min(6, self.displays.count())
        self.displays.setMaximumHeight(sum(self.displays.sizeHintForRow(i) for i in range(visible_rows))
                                       + 2 * self.displays.frameWidth())
        actions = QHBoxLayout()
        self.only = QPushButton(tr('Nur diesen verwenden'))
        self.all = QPushButton(tr('Alle verwenden'))
        for button in (self.only, self.all):
            button.setAutoDefault(False)
            actions.addWidget(button)
        actions.addStretch()
        layout.addLayout(actions)
        self.only.clicked.connect(lambda: self.select(True))
        self.all.clicked.connect(lambda: self.select(False))
        self.displays.itemChanged.connect(self.validate)
        self.displays.currentItemChanged.connect(self.validate)
        self.validate()
        self.fit_to_parent()

    def items(self):
        return [self.displays.item(i) for i in range(self.displays.count())]

    def selected_keys(self):
        return {item.data(Qt.UserRole) for item in self.items() if item.checkState() == Qt.Checked}

    def select(self, only):
        current = self.displays.currentItem()
        for item in self.items():
            if item.flags() & Qt.ItemIsUserCheckable:
                item.setCheckState(Qt.Checked if not only or item is current else Qt.Unchecked)

    def validate(self, *_):
        selected = self.selected_keys()
        current = self.displays.currentItem()
        fixed = {item.data(Qt.UserRole) for item in self.items() if not item.flags() & Qt.ItemIsUserCheckable}
        single = {current.data(Qt.UserRole)} if current else set()
        self.only.setEnabled(bool(single) and single != selected and (single & fixed) == (self.original & fixed))
        self.all.setEnabled(any(item.flags() & Qt.ItemIsUserCheckable and item.checkState() != Qt.Checked for item in self.items()))
        self.apply.setEnabled(bool(selected) and selected != self.original)
        self.status.setText(tr('Die Vorschau endet nach 15 Sekunden, wenn du sie nicht bestätigst.')
                            if selected else tr('Mindestens ein Bildschirm muss aktiv bleiben.'))

    def command(self, path):
        return ['--active', path, self.stamp, json.dumps(sorted(self.selected_keys()))]
