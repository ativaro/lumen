"""Choose the desktop's primary output in the existing settings window."""
from PySide6.QtCore import QSize, Qt, QTimer
from PySide6.QtGui import QGuiApplication, QIcon
from PySide6.QtWidgets import (QBoxLayout, QHeaderView, QHBoxLayout, QLabel, QPushButton,
    QSizePolicy, QStyledItemDelegate, QTreeWidget, QTreeWidgetItem, QVBoxLayout, QWidget)

from lumen_i18n import tr
from settings_process import SettingsProcess


class DisplayCells(QStyledItemDelegate):
    def sizeHint(self, option, index):
        return super().sizeHint(option, index) + QSize(12, 12)


class Displays(QWidget):
    def __init__(self, parent):
        super().__init__(parent)
        self.worker = SettingsProcess(self, 'lumen-displays')
        self.order = ''
        self.layout_stamp = ''
        self.active_outputs = []
        self.overview_message = ''
        self.writing = False
        self.editor = None
        self.identification = None
        self.request_activation = False
        self.refresh_timer = QTimer(self, singleShot=True, interval=180)
        self.refresh_timer.timeout.connect(self.refresh_if_visible)
        app = QGuiApplication.instance()
        if app.platformName() == 'xcb':
            for screen in app.screens():
                screen.geometryChanged.connect(self.screen_changed)
            app.screenAdded.connect(self.screen_added)
        else:
            app.screenAdded.connect(self.screen_changed)
        for signal in (app.screenRemoved, app.primaryScreenChanged):
            signal.connect(self.screen_changed)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        overview = QHBoxLayout()
        self.identify = QPushButton(tr('Bildschirme identifizieren'))
        self.identify.setObjectName('identifyDisplays')
        self.identify.setAutoDefault(False)
        self.identify.setEnabled(False)
        self.identify.clicked.connect(self.identify_outputs)
        overview.addWidget(self.identify)
        overview.addStretch()
        self.refresh = QPushButton(tr('Aktualisieren'))
        self.refresh.setAutoDefault(False)
        self.refresh.clicked.connect(lambda: self.load())
        overview.addWidget(self.refresh)
        layout.addLayout(overview)
        self.list = QTreeWidget()
        self.list.setRootIsDecorated(False)
        self.list.setSortingEnabled(False)
        self.list.setItemDelegate(DisplayCells(self.list))
        self.list.setAccessibleName(tr('Angeschlossene Bildschirme'))
        self.list.setHeaderLabels([tr('Bildschirm'), tr('Darstellung'), tr('Status')])
        self.list.header().setStretchLastSection(False)
        self.list.header().setSectionResizeMode(0, QHeaderView.Stretch)
        for col in (1, 2):
            self.list.header().setSectionResizeMode(col, QHeaderView.ResizeToContents)
        self.list.itemSelectionChanged.connect(self.selection)
        self.list.itemActivated.connect(self.edit)
        layout.addWidget(self.list, 1)

        actions = QHBoxLayout()
        self.primary = QPushButton(tr('Als Hauptbildschirm verwenden'))
        self.primary.clicked.connect(self.promote)
        self.primary.setEnabled(False)
        actions.addWidget(self.primary)
        self.adjust = QPushButton(tr('Anpassen …'))
        self.adjust.setEnabled(False)
        self.adjust.clicked.connect(self.edit)
        actions.addWidget(self.adjust)
        actions.addStretch()
        for btn in (self.primary, self.adjust):
            btn.setAutoDefault(False)
        layout.addLayout(actions)
        self.arrange = QPushButton(tr('Bildschirme anordnen …'))
        self.arrange.setAutoDefault(False)
        self.arrange.setEnabled(False)
        self.arrange.clicked.connect(self.edit_arrangement)
        self.mirror = QPushButton(tr('Bildschirm spiegeln …'))
        self.mirror.setAutoDefault(False)
        self.mirror.setEnabled(False)
        self.mirror.clicked.connect(self.edit_mirror)
        self.activation = QPushButton(tr('Aktive Bildschirme …'))
        self.activation.setAutoDefault(False)
        self.activation.setEnabled(False)
        self.activation.clicked.connect(self.edit_activation)
        action_bar = QWidget()
        action_bar.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        self.layout_actions = QBoxLayout(QBoxLayout.LeftToRight, action_bar)
        self.layout_actions.setContentsMargins(0, 0, 0, 0)
        for btn in (self.activation, self.arrange, self.mirror):
            self.layout_actions.addWidget(btn)
        layout.addWidget(action_bar)
        self.status = QLabel()
        self.status.setTextFormat(Qt.PlainText)
        self.status.setWordWrap(True)
        layout.addWidget(self.status)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        actions = self.layout_actions
        width = sum(actions.itemAt(i).sizeHint().width() for i in range(actions.count()))
        actions.setDirection(QBoxLayout.LeftToRight if self.width() >= width + 2 * actions.spacing()
                             else QBoxLayout.TopToBottom)

    def showEvent(self, event):
        super().showEvent(event)
        self.refresh_if_visible()

    def screen_changed(self, *_):
        if self.isVisible():
            self.clear_identification()
            self.identify.setEnabled(False)
            self.refresh_timer.start()

    def screen_added(self, screen):
        screen.geometryChanged.connect(self.screen_changed)
        self.screen_changed()

    def identify_outputs(self):
        if not self.identify.isEnabled():
            return
        if any(row.get('replicated') for row in self.active_outputs):
            self.clear_identification()
            self.show_status(tr('Gespiegelte Bildschirme zeigen denselben Inhalt. Für getrennte Kennungen musst du die Spiegelung aufheben.'))
            return
        if self.identification is None:
            from display_identification import DisplayIdentification
            self.identification = DisplayIdentification(self)
        outputs = [(number, row['name']) for number, row in enumerate(self.active_outputs, 1)]
        error = tr('Bildschirmkennungen konnten nicht angezeigt werden. Aktualisiere die Bildschirmübersicht und versuche es erneut.')
        if not self.identification.show_outputs(outputs):
            self.show_status(error)
        elif self.status.text() == error:
            self.show_status(self.overview_message)

    def clear_identification(self):
        if self.identification is not None:
            self.identification.clear()

    def refresh_if_visible(self):
        if self.isVisible() and not self.writing:
            self.load()

    def selected(self):
        item = self.list.currentItem()
        return item.data(0, Qt.UserRole) if item else {}

    def selection(self):
        row = self.selected()
        self.primary.setEnabled(self.list.isEnabled() and bool(row.get('canPromote')) and not row['primary'])

        self.mirror.setEnabled(self.list.isEnabled() and bool(row.get('canSetMirror')) and (
            bool(row.get('replicated')) or any(r.get('canSupplyMirror') and r['key'] != row.get('key')
                                                for r in self.active_outputs)))
        self.adjust.setEnabled(self.list.isEnabled() and bool(row.get('enabled') and row.get('key') and row.get('mode') and row.get('scale')))

    def edit(self, *_):
        if self.editor or not self.adjust.isEnabled():
            return
        from settings_display_preview import DisplayPreview
        self.open_editor(DisplayPreview(self.selected(), self))

    def edit_activation(self):
        if self.editor or not self.activation.isEnabled():
            return
        from settings_display_activation import DisplayActivation
        self.open_editor(DisplayActivation(self.connected_outputs, self.selected().get('key'), self.switch_stamp, self))

    def edit_mirror(self):
        if self.editor or not self.mirror.isEnabled():
            return
        from settings_display_preview import DisplayMirror
        self.open_editor(DisplayMirror(self.selected(), self.active_outputs, self.layout_stamp, self))

    def edit_arrangement(self):
        if self.editor or not self.arrange.isEnabled():
            return
        from settings_display_arrangement import DisplayArrangement
        self.open_editor(DisplayArrangement(self.active_outputs, self.selected().get('key'), self.layout_stamp, self))

    def open_editor(self, editor):
        self.editor = editor
        def closed(_):
            editor, self.editor = self.editor, None
            self.load(editor.message)
            editor.deleteLater()
        self.editor.finished.connect(closed)
        self.editor.open()

    def hideEvent(self, event):
        self.request_activation = False
        self.clear_identification()
        if self.editor:
            self.editor.finish('')
        super().hideEvent(event)

    def show_status(self, value):
        self.status.setText(value)
        self.status.setVisible(bool(value))

    def loading(self):
        self.clear_identification()
        self.identify.setEnabled(False)
        self.list.setEnabled(False)
        self.refresh.setEnabled(False)
        self.arrange.setEnabled(False)
        self.activation.setEnabled(False)
        self.selection()

    def load(self, message=''):
        if self.writing:
            return
        self.loading()
        self.worker.run(['--list'], lambda reply: self.render(reply, message))

    def render(self, reply, message=''):
        selected = self.selected().get('name')
        models = {s.name(): s.model().strip() for s in QGuiApplication.screens() if not s.geometry().isEmpty()}
        self.list.clear()
        rows = [r for r in reply.get('outputs', []) if r['name']]
        fallback = []
        if QGuiApplication.platformName() == 'xcb' and not any(r['enabled'] for r in rows):
            from display_identification import x11_outputs
            fallback = [dict(r, key=None, scale=None, enabled=True, canPromote=False)
                        for r in x11_outputs() if r['name'] in models]
        if fallback:
            active_names = {r['name'] for r in fallback}
            rows = fallback + [dict(r, key=None, canSetMirror=False) for r in rows if r['name'] not in active_names]
        self.list.setAccessibleName(tr('Bildschirme') if fallback else tr('Angeschlossene Bildschirme'))
        self.order = '' if fallback else reply.get('order', '')
        self.layout_stamp = '' if fallback else reply.get('layoutStamp', '')
        self.switch_stamp = '' if fallback else reply.get('switchStamp', '')
        self.connected_outputs = sorted(rows, key=lambda r: r['name'].casefold())
        self.active_outputs = [r for r in self.connected_outputs if r['enabled']]
        numbers = {r['name']: number for number, r in enumerate(self.active_outputs, 1)}
        self.identify.setEnabled(bool(numbers))
        can_switch = (len(self.connected_outputs) > 1 and self.switch_stamp
                      and all(r.get('key') and r.get('mirrorOf') for r in self.connected_outputs)
                      and any(r.get('canSwitch') and (not r['enabled'] or len(self.active_outputs) > 1)
                              for r in self.connected_outputs))
        self.activation.setEnabled(bool(can_switch))
        self.activation.setToolTip('' if can_switch else tr('Zum Umschalten muss ein weiterer verfügbarer Bildschirm angeschlossen sein.'))
        can_arrange = self.layout_stamp and len(self.active_outputs) > 1 and all(
            r.get('key') and r.get('logicalSize') and r.get('position') and not r.get('replicated')
            for r in self.active_outputs)
        self.arrange.setEnabled(bool(can_arrange))
        self.arrange.setToolTip('' if can_arrange else tr('Zum Anordnen brauchst du mindestens zwei eigenständige aktive Bildschirme.'))
        focus = active = None
        for row in self.connected_outputs:
            name = row['name']
            model = models.get(name)
            label = f'{numbers[name]} · {name}' if name in numbers else name
            if model and model != name:
                label += f'\n{model}'
            details = []
            if row['enabled']:
                if row['width'] and row['height']:
                    details.append(f"{row['width']} × {row['height']}")
                if row['scale']:
                    details.append(f"{row['scale'] * 100:g} %")
            state = tr('Hauptbildschirm') if row['primary'] else tr('Aktiv') if row['enabled'] else tr('Aus')
            if row.get('replicated'):
                state = tr('Gespiegelt')
                if row.get('mirrorOf'):
                    source = next((r['name'] for r in self.active_outputs if r['key'] == row['mirrorOf']), None)
                    if source:
                        details.append(tr('Wie auf {0}', source))
            item = QTreeWidgetItem([label, ' · '.join(details) or '—', state])
            item.setData(0, Qt.UserRole, row)
            item.setIcon(0, QIcon.fromTheme('video-display'))
            item.setToolTip(0, label)
            self.list.addTopLevelItem(item)
            if name == selected:
                focus = item
            if row['primary']:
                active = item
        self.list.setCurrentItem(focus or active or self.list.topLevelItem(0))
        self.list.setEnabled(True)
        self.refresh.setEnabled(True)
        self.selection()
        if fallback:
            message = tr('X11 meldet die aktiven Bildschirme. Du kannst sie identifizieren. Die Bildschirmverwaltung ist zurzeit nicht verfügbar.')
        elif 'outputs' not in reply:
            message = tr('Bildschirme konnten nicht gelesen werden. Prüfe die Verbindung zur Desktop-Sitzung.')
        elif not rows:
            message = tr('Keine angeschlossenen Bildschirme gefunden.')
        elif not any(r['canPromote'] for r in reply['outputs'] if r['enabled']):
            message = tr('Die Auswahl des Hauptbildschirms ist hier nur in den erweiterten Einstellungen verfügbar.')
        self.overview_message = message
        self.show_status(message)
        if self.request_activation:
            self.request_activation = False
            if can_switch:
                self.edit_activation()
            elif self.active_outputs and not message:
                self.show_status(self.activation.toolTip())

    def promote(self):
        if not self.primary.isEnabled():
            return
        row = self.selected()
        self.writing = True
        self.loading()
        self.show_status(tr('Hauptbildschirm wird gewechselt …'))
        def done(reply):
            self.writing = False
            if 'outputs' in reply:
                self.render(reply, tr('Hauptbildschirm festgelegt.'))
            else:
                error = {
                    'changed': tr('Die Bildschirmkonfiguration hat sich geändert. Bitte prüfe die neue Auswahl.'),
                    'busy': tr('Ein anderer Bildschirmwechsel läuft. Bitte versuche es erneut.'),
                }.get(reply.get('error'), tr('Der Wechsel konnte nicht bestätigt werden. Prüfe den aktuellen Hauptbildschirm.'))
                self.load(error)
        self.worker.run(['--primary', row['key'], self.order], done)
