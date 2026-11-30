"""Choose the live keyboard layout and edit the XKB layout order for this user."""
import gettext

from PySide6.QtCore import Qt, QTimer, SLOT, Slot
from PySide6.QtDBus import QDBusConnection, QDBusServiceWatcher
from PySide6.QtWidgets import (QBoxLayout, QComboBox, QDialog, QDialogButtonBox, QHBoxLayout, QLabel, QLineEdit,
                               QListView, QListWidget, QListWidgetItem, QPushButton, QVBoxLayout, QWidget)

from lumen_i18n import language, tr
from settings_process import SettingsProcess


class LayoutPicker(QDialog):
    def __init__(self, parent, catalog, existing):
        super().__init__(parent)
        self.setWindowTitle(tr('Belegung hinzufügen'))
        self.resize(490, 460)
        self.rows = sorted((title or layout, layout, variant) for (layout, variant), title in catalog.items()
                           if (layout, variant) not in existing)
        layout = QVBoxLayout(self)
        self.search = QLineEdit(placeholderText=tr('Sprache, Variante oder Kürzel suchen …'))
        self.search.setAccessibleName(tr('Belegungen durchsuchen'))
        self.results = QListWidget()
        self.results.setWordWrap(True)
        self.results.setResizeMode(QListView.Adjust)
        self.results.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.results.setAccessibleName(tr('Verfügbare Belegungen'))
        self.buttons = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        self.buttons.button(QDialogButtonBox.Ok).setText(tr('Hinzufügen'))
        layout.addWidget(self.search)
        layout.addWidget(self.results, 1)
        layout.addWidget(self.buttons)
        self.search.textChanged.connect(self.filter)
        self.results.itemActivated.connect(lambda _: self.accept())
        self.buttons.accepted.connect(self.accept)
        self.buttons.rejected.connect(self.reject)
        self.filter('')
        self.search.setFocus()

    def filter(self, query):
        self.results.clear()
        terms = query.casefold().split()
        def rank(row):
            title, layout, variant = row
            codes = [layout, variant] if variant else [layout]
            return (terms != codes, not all(term in codes for term in terms), title.casefold(), layout, variant)
        for title, layout, variant in sorted(self.rows, key=rank) if terms else self.rows:
            code = layout + (f' · {variant}' if variant else '')
            text = f'{title}  ·  {code}'
            if all(word in text.casefold() for word in terms):
                item = QListWidgetItem(text, self.results)
                item.setToolTip(text)
                item.setData(Qt.UserRole, (layout, variant))
        if self.results.count():
            self.results.setCurrentRow(0)
        self.buttons.button(QDialogButtonBox.Ok).setEnabled(bool(self.results.count()))


class LayoutOrder(QListWidget):
    def sizeHint(self):
        hint = super().sizeHint()
        rows = max(2, min(7, self.count()))
        hint.setHeight(rows * max(self.fontMetrics().height(), self.sizeHintForRow(0)) + 2 * self.frameWidth())
        return hint


class KeyboardLayouts(QWidget):
    def __init__(self, parent):
        super().__init__(parent)
        self.worker = SettingsProcess(self, 'lumen-app-style')
        self.live_worker = SettingsProcess(self, 'lumen-app-style')
        self.state, self.live = {}, {}
        self.order = []
        self.names = {}
        self.translate_layout = str
        self.busy = self.writing = False
        self.watcher = None
        self.refresh = QTimer(self, singleShot=True, interval=75)
        self.refresh.timeout.connect(self.read_live)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        self.active = QComboBox()
        self.active.setSizeAdjustPolicy(QComboBox.AdjustToMinimumContentsLengthWithIcon)
        self.active.activated.connect(self.switch)
        self.list = LayoutOrder()
        for title, widget in [(tr('Jetzt verwenden'), self.active),
                              (tr('Gespeicherte Reihenfolge'), self.list)]:
            label = QLabel(title)
            widget.setAccessibleName(title)
            label.setBuddy(widget)
            if widget is self.active:
                self.live_label = label
            layout.addWidget(label)
            layout.addWidget(widget)
        self.list.currentRowChanged.connect(self.controls)
        self.actions = {}
        self.edit_row = QBoxLayout(QBoxLayout.LeftToRight)
        layout.addLayout(self.edit_row)
        for parent_layout, commands in [
            (self.edit_row, [('add', 'Hinzufügen …', self.add), ('remove', 'Entfernen', self.remove)]),
            (self.edit_row, [('up', 'Nach oben', lambda: self.move(-1)), ('down', 'Nach unten', lambda: self.move(1))]),
            (layout, [('save', 'Übernehmen', self.save), ('reload', 'Neu laden', self.load)])]:
            buttons = QHBoxLayout()
            for name, title, action in commands:
                b = QPushButton(tr(title))
                b.setAutoDefault(False)
                b.clicked.connect(action)
                buttons.addWidget(b)
                self.actions[name] = b
            parent_layout.addLayout(buttons)
            if parent_layout is layout:
                buttons.addStretch()
        self.edit_row.setAlignment(Qt.AlignLeft)
        self.actions['save'].setObjectName('primary')
        self.status = QLabel(wordWrap=True, textFormat=Qt.PlainText)
        layout.addWidget(self.status)
        layout.addStretch()
        self.controls()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        width = sum(self.actions[key].sizeHint().width() for key in ('add', 'remove', 'up', 'down'))
        wrap = event.size().width() < width + 3 * self.layout().spacing()
        self.edit_row.setDirection(QBoxLayout.TopToBottom if wrap else QBoxLayout.LeftToRight)

    def showEvent(self, event):
        super().showEvent(event)
        if self.watcher is None:
            bus = QDBusConnection.sessionBus()
            service = 'org.kde.keyboard'
            self.watcher = QDBusServiceWatcher(service, bus, QDBusServiceWatcher.WatchForOwnerChange, self)
            self.watcher.serviceOwnerChanged.connect(self.live_changed)
            for name, slot in [('layoutListChanged', 'live_changed()'), ('layoutChanged', 'live_changed(uint)')]:
                bus.connect(service, '/Layouts', 'org.kde.KeyboardLayouts', name, self, SLOT(slot))
        if not self.busy:
            if self.dirty():
                self.read_live()
            else:
                self.load()

    def hideEvent(self, event):
        self.refresh.stop()
        self.live_worker.cancel()
        super().hideEvent(event)

    @Slot()
    @Slot('uint')
    def live_changed(self, *_):
        if self.isVisible():
            self.refresh.start()

    def read_live(self):
        if self.isVisible() and not self.busy:
            self.live_worker.run(['--layout-live'], lambda r: self.draw_live(r.get('live')))

    def draw_live(self, live):
        self.live = live or {}
        self.active.clear()
        for short, label, title in self.live.get('rows', []):
            title = self.translate_layout(title) or short
            self.active.addItem(f'{title} · {label}' if label else title)
        if self.active.count():
            self.active.setCurrentIndex(self.live['index'])
        else:
            self.active.addItem(tr('In dieser Sitzung nicht verfügbar'))
        self.controls()

    def switch(self, index):
        if self.busy or not self.live or index == self.live['index']:
            return
        self.begin(write=True)

        def switched(reply):
            self.busy = self.writing = False
            if 'live' in reply:
                self.status.clear()
                self.draw_live(reply['live'])
            else:
                self.controls()
                self.status.setText(tr('Die aktive Belegung hat sich geändert. Prüfe die Auswahl erneut.'))
            self.read_live()
        self.worker.run(['--switch-layout'], switched, payload={'before': self.live, 'index': index})

    def begin(self, write=False):
        self.busy, self.writing = True, write
        self.live_worker.cancel()
        self.controls()

    def load(self, checked=False, *, message=''):
        self.begin()

        def loaded(reply):
            self.state = reply.get('state', {})
            self.translate_layout = gettext.translation('xkeyboard-config', languages=[language()], fallback=True).gettext
            self.names = {(code, variant): self.translate_layout(title) for code, variant, title in reply.get('catalog', [])}
            self.order = list(range(len(self.state.get('layouts', []))))
            self.busy = self.writing = False
            self.draw_live(reply.get('live'))
            self.render(0)
            status = message
            if not self.state:
                status = tr('Die Tastaturbelegungen konnten nicht geladen werden.')
            elif self.state['system']:
                status = tr('Die Sitzung folgt der systemweiten Tastaturbelegung.')
            elif self.state['locked']:
                status = ' '.join(filter(None, (status, tr('Gesperrte Vorgaben werden vom System verwaltet.'))))
            if self.state and not self.names:
                status = ' '.join(filter(None, (status, tr('Der Katalog für neue Belegungen ist nicht verfügbar.'))))
            self.status.setText(status)
        self.worker.run(['--keyboard-layouts'], loaded)

    def entry(self, item):
        if isinstance(item, dict):
            return item['id'], item['variant'], ''
        def value(key):
            values = self.state[key]
            return values[item] if item < len(values) else ''
        return value('layouts'), value('variants'), value('labels')

    def render(self, selection):
        self.list.clear()
        for item in self.order:
            code, variant, label = self.entry(item)
            title = self.names.get((code, variant)) or ' · '.join(filter(None, (code, variant)))
            self.list.addItem(f'{title} · {label}' if label else title)
        if self.order:
            self.list.setCurrentRow(min(selection, len(self.order)-1))
        elif self.state:
            titles = [self.translate_layout(row[2]) for row in self.live.get('rows', []) if row[2]]
            default = tr('Systemvorgabe')
            hint = QListWidgetItem(' · '.join([default, *titles]) if not self.state['layouts'] else default, self.list)
            hint.setFlags(Qt.NoItemFlags)
        self.controls()

    def dirty(self):
        return self.order != list(range(len(self.state.get('layouts', []))))

    def controls(self, *_):
        if not hasattr(self, 'actions') or 'reload' not in self.actions:
            return
        ready = bool(self.state) and not self.busy and not self.state['system']
        index = self.list.currentRow()
        selected = 0 <= index < len(self.order)
        editable = ready and len(self.state['locked']) < 3
        scope = {'window': 'Jetzt verwenden (für dieses Fenster)', 'winclass': 'Jetzt verwenden (für diese Anwendung)',
                 'desktop': 'Jetzt verwenden (für diese Arbeitsfläche)'}
        title = tr(scope.get(self.state.get('scope', '').lower(), 'Jetzt verwenden'))
        self.active.setAccessibleName(title)
        self.live_label.setText(title)
        self.active.setEnabled(not self.busy and len(self.live.get('rows', [])) > 1)
        self.list.setEnabled(not self.busy)
        self.actions['add'].setEnabled(editable and bool(self.names) and 'layouts' not in self.state['locked'])
        self.actions['remove'].setEnabled(editable and selected and 'layouts' not in self.state['locked'])
        self.actions['up'].setEnabled(editable and selected and index > 0)
        self.actions['down'].setEnabled(editable and selected and index + 1 < len(self.order))
        self.actions['save'].setEnabled(editable and self.dirty())
        self.actions['reload'].setEnabled(not self.busy)

    def inherited(self):
        if self.order or self.state.get('layouts'):
            return []
        resolved = []
        for short, _, title in self.live.get('rows', []):
            matches = [key for key, name in self.names.items() if name == self.translate_layout(title) and (not short or key[0] == short)]
            if len(matches) != 1 or matches[0] in resolved:
                return []
            resolved.append(matches[0])
        return [dict(id=code, variant=variant) for code, variant in resolved]

    def add(self):
        inherited = self.inherited()
        existing = {self.entry(item)[:2] for item in (self.order or inherited)}
        picker = LayoutPicker(self, self.names, existing)
        if picker.exec() == QDialog.Accepted and picker.results.currentItem():
            layout, variant = picker.results.currentItem().data(Qt.UserRole)
            self.order.extend(inherited)
            self.order.append(dict(id=layout, variant=variant))
            if not inherited and not self.state['layouts'] and len(self.order) == 1:
                self.status.setText(tr('Beim Übernehmen ersetzt diese Liste die Systemvorgabe.'))
            self.render(len(self.order)-1)
        picker.deleteLater()

    def remove(self):
        i = self.list.currentRow()
        if 0 <= i < len(self.order):
            self.order.pop(i)
            self.render(i)

    def move(self, offset):
        i = self.list.currentRow()
        j = i + offset
        if 0 <= i < len(self.order) and 0 <= j < len(self.order):
            self.order.insert(j, self.order.pop(i))
            self.render(j)

    def save(self):
        if self.busy or not self.dirty():
            return
        self.begin(write=True)

        def saved(reply):
            self.busy = self.writing = False
            if 'state' in reply:
                self.load(message=tr('Gespeichert.'))
            elif reply.get('error') in ('changed', 'locked', 'missing'):
                self.load(message=tr('Die Vorgaben haben sich geändert oder sind gesperrt. Prüfe den aktuellen Stand.'))
            else:
                self.controls()
                message = {'keymap': 'Diese Kombination kann das System nicht als Tastaturbelegung laden.',
                           'busy': 'Ein anderes Fenster speichert gerade. Versuche es gleich erneut.',
                           'configuration': 'Die vorhandene Konfiguration enthält zusätzliche Variantennamen oder Beschriftungen. Prüfe sie vor dem Bearbeiten.'}
                self.status.setText(tr(message.get(reply.get('error'), 'Die Tastaturbelegungen konnten nicht gespeichert werden.')))
        self.worker.run(['--set-layouts'], saved, payload={'before': self.state, 'order': self.order.copy()})
