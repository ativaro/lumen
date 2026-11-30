"""Place physical monitors relative to each other and try the entire layout."""
import json

from PySide6.QtCore import QEvent, QRect, QSize, Qt
from PySide6.QtWidgets import (QApplication, QComboBox, QFormLayout, QHBoxLayout, QPushButton,
                               QRubberBand, QSizePolicy, QVBoxLayout, QWidget)

from lumen_i18n import tr
from settings_display_preview import GuardedDisplayDialog
from settings_process import SettingsProcess


class MonitorMap(QWidget):
    def __init__(self, rows, select, drop):
        super().__init__()
        self.rows = rows
        self.positions = {}
        self.tiles = {}
        self.drop = drop
        self.press_position = None
        self.dragging = False
        self.edge = QRubberBand(QRubberBand.Rectangle, self)
        self.edge.setAttribute(Qt.WA_TransparentForMouseEvents)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Preferred)
        for number, row in enumerate(rows, 1):
            key = row['key']
            tile = QPushButton(self)
            tile.setAutoDefault(False)
            tile.setCheckable(True)
            tile.setToolTip(row['name'])
            tile.setAccessibleName(tr('Bildschirm {0} · {1}', number, row['name']))
            tile.clicked.connect(lambda _, k=key: select(k))
            tile.setProperty('monitorKey', key)
            tile.installEventFilter(self)
            self.tiles[key] = tile

    def drop_edge(self, source, pos):
        for key, tile in self.tiles.items():
            rect = tile.geometry()
            if tile is source or not rect.contains(pos):
                continue
            # Compare relative distances so even a portrait display has four drop zones.
            edges = {
                'left': ((pos.x() - rect.left()) / rect.width(), QRect(rect.left(), rect.top(), 4, rect.height())),
                'right': ((rect.right() - pos.x()) / rect.width(), QRect(rect.right() - 3, rect.top(), 4, rect.height())),
                'above': ((pos.y() - rect.top()) / rect.height(), QRect(rect.left(), rect.top(), rect.width(), 4)),
                'below': ((rect.bottom() - pos.y()) / rect.height(), QRect(rect.left(), rect.bottom() - 3, rect.width(), 4)),
            }
            side = min(edges, key=lambda s: edges[s][0])
            return key, side, edges[side][1]
        return None

    def eventFilter(self, tile, event):
        kind = event.type()
        if kind == QEvent.MouseButtonPress and event.button() == Qt.LeftButton:
            self.press_position = event.globalPosition().toPoint()
            self.dragging = False
        elif kind == QEvent.MouseMove and self.press_position is not None and event.buttons() & Qt.LeftButton:
            pos = event.globalPosition().toPoint()
            if (pos - self.press_position).manhattanLength() >= QApplication.startDragDistance():
                self.dragging = True
            if self.dragging:
                target = self.drop_edge(tile, self.mapFromGlobal(pos))
                if target:
                    self.edge.setGeometry(target[2])
                    self.edge.show()
                    self.edge.raise_()
                else:
                    self.edge.hide()
                return True
        elif kind == QEvent.MouseButtonRelease and event.button() == Qt.LeftButton:
            self.press_position = None
            self.edge.hide()
            if self.dragging:
                self.dragging = False
                tile.setDown(False)
                target = self.drop_edge(tile, self.mapFromGlobal(event.globalPosition().toPoint()))
                if target:
                    self.drop(tile.property('monitorKey'), target[0], target[1])
                return True
        return super().eventFilter(tile, event)

    def sizeHint(self):
        return QSize(360, 140)

    def show_layout(self, positions, selected):
        self.positions = positions
        for key, tile in self.tiles.items():
            tile.setChecked(key == selected)
        self.place_tiles()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self.place_tiles()

    def place_tiles(self):
        if not self.positions:
            return
        right = max(self.positions[r['key']][0] + r['logicalSize'][0] for r in self.rows)
        bottom = max(self.positions[r['key']][1] + r['logicalSize'][1] for r in self.rows)
        ratio = min(self.width() / right, self.height() / bottom)
        left = (self.width() - right * ratio) / 2
        top = (self.height() - bottom * ratio) / 2
        for number, row in enumerate(self.rows, 1):
            key = row['key']
            x, y = self.positions[key]
            w, h = row['logicalSize']
            tile = self.tiles[key]
            tile.setGeometry(round(left + x * ratio), round(top + y * ratio),
                             max(1, round(w * ratio) - 2), max(1, round(h * ratio) - 2))
            text = f"{number} · {row['name']}"
            tile.setText(text if tile.fontMetrics().horizontalAdvance(text) + 24 <= tile.width() else str(number))


class DisplayArrangement(GuardedDisplayDialog):
    def __init__(self, rows, selected, stamp, parent):
        super().__init__(tr('Bildschirme anordnen'), parent)
        self.rows = {r['key']: r for r in rows}
        self.stamp = stamp
        self.check = SettingsProcess(self, 'lumen-displays')
        self.positions = {k: (r['position']['x'], r['position']['y']) for k, r in self.rows.items()}
        self.normalize()
        self.original = self.positions.copy()
        layout = QVBoxLayout(self.controls)
        layout.setContentsMargins(0, 0, 0, 0)
        self.screen = QComboBox()
        self.reference = QComboBox()
        self.map = MonitorMap(rows, self.select_tile, self.drop_tile)
        layout.addWidget(self.map)
        form = QFormLayout()
        for number, row in enumerate(rows, 1):
            self.screen.addItem(f"{number} · {row['name']}", row['key'])
        form.addRow(tr('Bildschirm'), self.screen)
        form.addRow(tr('Bezugsschirm'), self.reference)
        layout.addLayout(form)
        actions = QHBoxLayout()
        self.directions = {}
        for direction, label in [('left', tr('Links')), ('right', tr('Rechts')),
                                 ('above', tr('Darüber')), ('below', tr('Darunter'))]:
            button = QPushButton(label)
            button.setAutoDefault(False)
            button.clicked.connect(lambda _, side=direction: self.place(side))
            actions.addWidget(button)
            self.directions[direction] = button
        layout.addLayout(actions)
        self.screen.setCurrentIndex(max(0, self.screen.findData(selected)))
        self.screen.currentIndexChanged.connect(self.select)
        self.select()
        self.status.setText(tr('Ziehe einen Bildschirm an die Kante eines anderen oder wähle die Position unten.'))
        self.fit_to_parent()

    def drop_tile(self, key, anchor, side):
        self.select_tile(key)
        self.reference.setCurrentIndex(self.reference.findData(anchor))
        self.place(side)

    def select_tile(self, key):
        self.screen.setCurrentIndex(self.screen.findData(key))
        self.map.show_layout(self.positions, key)

    def select(self):
        selected = self.screen.currentData()
        previous = self.reference.currentData()
        self.reference.clear()
        for i in range(self.screen.count()):
            if self.screen.itemData(i) != selected:
                self.reference.addItem(self.screen.itemText(i), self.screen.itemData(i))
        self.reference.setCurrentIndex(max(0, self.reference.findData(previous)))
        self.map.show_layout(self.positions, selected)

    def normalize(self):
        dx = min(x for x, _ in self.positions.values())
        dy = min(y for _, y in self.positions.values())
        self.positions = {k: (x - dx, y - dy) for k, (x, y) in self.positions.items()}

    def place(self, side):
        key, anchor = self.screen.currentData(), self.reference.currentData()
        x, y = self.positions[anchor]
        w, h = self.rows[key]['logicalSize']
        aw, ah = self.rows[anchor]['logicalSize']
        if side in ('left', 'right'):
            self.positions[key] = (x - w if side == 'left' else x + aw, y + (ah - h) // 2)
        else:
            self.positions[key] = (x + (aw - w) // 2, y - h if side == 'above' else y + ah)
        self.normalize()
        self.map.show_layout(self.positions, key)
        self.apply.setEnabled(False)
        self.check.cancel()
        if self.positions == self.original:
            self.status.setText(tr('Dies ist die aktuelle Anordnung.'))
            return
        self.status.setText(tr('Anordnung wird geprüft …'))
        self.check.run(['--check-arrangement', self.stamp, json.dumps(self.positions)], self.checked)

    def checked(self, reply):
        if self.phase != 'edit':
            return
        if reply.get('valid'):
            self.apply.setEnabled(True)
            self.status.setText(tr('Die Vorschau endet nach 15 Sekunden, wenn du sie nicht bestätigst.'))
            return
        self.status.setText({
            'overlap': tr('Zwei Bildschirme überlappen sich. Versetze einen der beiden.'),
            'disconnected': tr('Jeder Bildschirm braucht eine gemeinsame Kante mit der Anordnung.'),
            'changed': tr('Die Bildschirmkonfiguration hat sich geändert. Bitte prüfe die neue Auswahl.'),
        }.get(reply.get('error'), tr('Die Anordnung konnte nicht geprüft werden.')))

    def command(self, path):
        return ['--arrange', path, self.screen.currentData(), self.stamp, json.dumps(self.positions)]
