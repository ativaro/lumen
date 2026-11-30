"""Window rules for applications with a regular system window."""
from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (QCheckBox, QComboBox, QDialog, QDialogButtonBox, QFormLayout,
                               QHBoxLayout, QLabel, QLineEdit, QListWidget, QListWidgetItem, QMenu, QToolButton,
                               QMessageBox, QPushButton, QSpinBox, QVBoxLayout, QWidget)

from lumen_i18n import tr
from settings_process import SettingsProcess


CHOICES = {
    'maximize': [('ignore', 'Anwendung entscheidet'), ('initially-on', 'Maximiert öffnen'),
                 ('initially-off', 'In normaler Größe öffnen'), ('always-on', 'Maximiert halten'),
                 ('always-off', 'Normale Größe beibehalten')],
    'above': [('ignore', 'Anwendung entscheidet'), ('initially-on', 'Im Vordergrund öffnen'),
              ('initially-off', 'Ohne Vorrang öffnen'), ('always-on', 'Im Vordergrund halten'),
              ('always-off', 'Vorrang verhindern')],
}
ERRORS = {'changed': 'Die Regeln wurden inzwischen geändert. Lade die Liste neu.',
          'locked': 'Diese Einstellung wird zentral verwaltet.',
          'busy': 'Ein anderes Fenster speichert gerade. Versuche es gleich erneut.',
          'advanced': 'Diese Regel enthält zusätzliche Bedingungen. Öffne den erweiterten Editor.'}


class RuleEditor(QDialog):
    submitted = Signal(dict)

    def __init__(self, parent, rule=None):
        super().__init__(parent)
        self.original = rule
        self.writing = False
        self.picking = False
        self.setWindowTitle(tr('Fensterregel bearbeiten') if rule else tr('Neue Fensterregel'))
        self.setWindowModality(Qt.WindowModal)
        layout = QVBoxLayout(self)
        form = QFormLayout()
        form.setRowWrapPolicy(QFormLayout.WrapLongRows)
        form.setFieldGrowthPolicy(QFormLayout.AllNonFixedFieldsGrow)
        layout.addLayout(form)
        self.app = QLineEdit()
        self.app.setMaxLength(320)
        self.app.setPlaceholderText(tr('App-Kennung'))
        self.app.setAccessibleName(tr('Anwendung'))
        self.pick = QPushButton(tr('Fenster auswählen …'))
        field = QHBoxLayout()
        field.addWidget(self.app, 1)
        field.addWidget(self.pick)
        form.addRow(tr('Anwendung'), field)
        self.scope = QComboBox()
        self.scope.setAccessibleName(tr('Gilt für'))
        self.scope.addItem(tr('Normale Anwendungsfenster'), False)
        self.scope.addItem(tr('Alle Fenstertypen dieser App'), True)
        form.addRow(tr('Gilt für'), self.scope)
        self.title_mode = QComboBox()
        self.title_mode.setAccessibleName(tr('Fenstertitel'))
        for value, label in [(None, 'Alle Titel'), ('contains', 'Enthält'), ('exact', 'Entspricht genau')]:
            self.title_mode.addItem(tr(label), value)
        self.title_text = QLineEdit()
        self.title_text.setMaxLength(512)
        self.title_text.setAccessibleName(tr('Titeltext'))
        self.title_text.setPlaceholderText(tr('Titeltext'))
        titles = QHBoxLayout()
        titles.addWidget(self.title_mode)
        titles.addWidget(self.title_text, 1)
        form.addRow(tr('Fenstertitel'), titles)
        self.name = QLineEdit()
        self.name.setMaxLength(512)
        self.name.setPlaceholderText(tr('Optionaler Name für die Liste'))
        self.name.setAccessibleName(tr('Regelname'))
        form.addRow(tr('Regelname'), self.name)
        self.combos = {}
        def add_effect(key, title):
            combo = QComboBox()
            for value, label in CHOICES[key]:
                combo.addItem(tr(label), value)
            form.addRow(tr(title), combo)
            combo.setAccessibleName(tr(title))
            self.combos[key] = combo

        add_effect('maximize', 'Maximierung')
        self.size_mode = QComboBox()
        self.size_mode.setAccessibleName(tr('Fenstermaße'))
        for value, label in [(None, 'Anwendung entscheidet'), ('initial', 'Beim Öffnen setzen'), ('fixed', 'Manuelles Ändern sperren')]:
            self.size_mode.addItem(tr(label), value)
        form.addRow(tr('Fenstermaße'), self.size_mode)
        self.dimensions_row = QWidget()
        measures = QHBoxLayout(self.dimensions_row)
        measures.setContentsMargins(0, 0, 0, 0)
        self.width_box, self.height_box = QSpinBox(), QSpinBox()
        for spin, label, initial in ((self.width_box, 'Breite', 960), (self.height_box, 'Höhe', 640)):
            spin.setAccessibleName(tr(label))
            spin.setRange(1, 32767)
            spin.setValue(initial)
            spin.setSuffix(' px')
            if spin is self.height_box:
                measures.addWidget(QLabel('×'))
            measures.addWidget(spin)
        measures.addStretch()
        self.form = form
        form.addRow(tr('Breite × Höhe'), self.dimensions_row)
        add_effect('above', 'Vordergrund')
        self.enabled = QCheckBox(tr('Regel aktiv'))
        layout.addWidget(self.enabled)
        self.enabled.setChecked(not rule or rule['enabled'])
        if rule:
            self.scope.setCurrentIndex(int(rule['all_types']))
            self.app.setText(rule['app'])
            self.name.setText(rule['name'])
            if title_filter := rule.get('title_filter'):
                self.title_mode.setCurrentIndex(self.title_mode.findData(title_filter['mode']))
                self.title_text.setText(title_filter['text'])
            if size := rule.get('dimensions'):
                self.size_mode.setCurrentIndex(self.size_mode.findData(size['mode']))
                self.width_box.setValue(size['width'])
                self.height_box.setValue(size['height'])
            for key, combo in self.combos.items():
                combo.setCurrentIndex(combo.findData(rule[key]))
        self.status = QLabel(wordWrap=True, textFormat=Qt.PlainText)
        layout.addWidget(self.status)
        self.buttons = QDialogButtonBox(QDialogButtonBox.Save | QDialogButtonBox.Cancel)
        self.save = self.buttons.button(QDialogButtonBox.Save)
        self.save.setObjectName('primary')
        layout.addWidget(self.buttons)
        self.buttons.rejected.connect(self.reject)
        self.buttons.accepted.connect(lambda: self.submitted.emit(self.values()))
        self.picker = SettingsProcess(self, 'lumen-app-style')
        self.pick.clicked.connect(self.select_window)
        self.scope.currentIndexChanged.connect(self.refresh)
        self.title_mode.currentIndexChanged.connect(self.refresh)
        self.size_mode.currentIndexChanged.connect(self.refresh)
        self.title_text.textChanged.connect(self.refresh)
        self.width_box.valueChanged.connect(self.refresh)
        self.height_box.valueChanged.connect(self.refresh)
        self.app.textChanged.connect(self.refresh)
        self.name.textChanged.connect(self.refresh)
        self.enabled.toggled.connect(self.refresh)
        for combo in self.combos.values():
            combo.currentIndexChanged.connect(self.refresh)
        self.refresh()

    def values(self):
        app = self.app.text().strip()
        data = {'name': self.name.text().strip() or app, 'app': app, 'enabled': self.enabled.isChecked(),
                'all_types': self.scope.currentData(),
                **{key: combo.currentData() for key, combo in self.combos.items()}}

        if self.title_mode.currentData():
            data['title_filter'] = {'mode': self.title_mode.currentData(), 'text': self.title_text.text()}
        if self.size_mode.currentData():
            data['dimensions'] = {'mode': self.size_mode.currentData(), 'width': self.width_box.value(),
                                  'height': self.height_box.value()}
        # Explicitly clear old criteria when the user switches back to the default.
        if self.original:
            for key in ('title_filter', 'dimensions'):
                if key in self.original:
                    data.setdefault(key, None)
        return data

    def refresh(self):
        available = not self.writing and not self.picking
        self.title_text.setVisible(self.title_mode.currentData() is not None)
        self.form.setRowVisible(self.dimensions_row, self.size_mode.currentData() is not None)
        for field in (self.pick, self.app, self.scope, self.name, self.enabled, self.title_mode, self.title_text,
                      self.size_mode, self.width_box, self.height_box, *self.combos.values()):
            field.setEnabled(available)
        self.buttons.button(QDialogButtonBox.Cancel).setEnabled(not self.writing)
        row = self.values()
        valid = bool(row['app']) and len(row['app'].encode()) <= 320 and len(row['name'].encode()) <= 512
        if title := row.get('title_filter'):
            valid = valid and bool(title['text'].strip()) and len(title['text'].encode()) <= 512
        effect = bool(row.get('dimensions')) or any(row[key] != 'ignore' for key in self.combos)
        self.save.setEnabled(available and valid and row != self.original and effect)

    def select_window(self):
        self.picking = True
        self.refresh()
        self.status.setText(tr('Klicke auf ein Anwendungsfenster. Escape bricht die Auswahl ab.'))
        self.picker.run(['--pick-window-class'], self.picked, timeout_ms=95000)

    def picked(self, reply):
        self.picking = False
        if reply.get('error') == 'busy':
            self.status.setText(tr('In einem anderen Fenster läuft bereits eine Fensterauswahl.'))
        elif reply.get('app'):
            self.app.setText(reply['app'])
            if self.title_mode.currentData() is None or not self.title_text.text():
                self.title_text.setText(reply.get('caption') or '')
            if self.size_mode.currentData() is None and reply.get('width') and reply.get('height'):
                self.width_box.setValue(reply['width'])
                self.height_box.setValue(reply['height'])
            self.status.clear()
        else:
            self.status.setText('' if reply.get('error') == 'cancelled' else
                                tr('Keine App-Kennung erkannt. Wähle ein normales Fenster oder gib die Kennung ein.'))
        self.refresh()

    def reject(self):
        if not self.writing:
            super().reject()


class WindowRules(QWidget):
    def __init__(self, parent):
        super().__init__(parent)
        self.worker = SettingsProcess(self, 'lumen-app-style')
        self.rows = {}
        self.stamp = None
        self.busy = self.locked = False
        self.editor = None
        self.placement_dialog = None
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        self.list = QListWidget()
        self.list.setAccessibleName(tr('Fensterregeln'))
        self.list.setWordWrap(True)
        layout.addWidget(self.list, 1)
        self.detail = QLabel(wordWrap=True, textFormat=Qt.PlainText)
        layout.addWidget(self.detail)
        buttons = QHBoxLayout()
        self.add = QPushButton(tr('Neue Regel …'))
        self.add.setObjectName('primary')
        self.edit = QPushButton(tr('Bearbeiten …'))
        self.more = QToolButton()
        self.more.setText(tr('Weitere Aktionen'))
        self.more.setPopupMode(QToolButton.InstantPopup)
        menu = QMenu(self.more)
        self.more.setMenu(menu)
        self.earlier = menu.addAction(tr('Höhere Priorität'))
        self.later = menu.addAction(tr('Niedrigere Priorität'))
        menu.addSeparator()
        self.remove = menu.addAction(tr('Regel entfernen …'))
        self.reload = menu.addAction(tr('Neu laden'))
        for button in (self.add, self.edit):
            button.setAutoDefault(False)
            buttons.addWidget(button)
        buttons.addWidget(self.more)
        buttons.addStretch()
        layout.addLayout(buttons)
        self.placements = QPushButton(tr('Bildschirm pro App …'))
        self.placements.setAutoDefault(False)
        self.placements.clicked.connect(self.open_placements)
        layout.addWidget(self.placements, 0, Qt.AlignLeft)
        self.status = QLabel(wordWrap=True, textFormat=Qt.PlainText)
        layout.addWidget(self.status)
        self.list.currentItemChanged.connect(self.controls)
        self.list.itemActivated.connect(lambda: self.edit.click())
        self.add.clicked.connect(lambda: self.open_editor(None))
        self.edit.clicked.connect(lambda: self.open_editor(self.selected()))
        self.remove.triggered.connect(self.confirm_remove)
        self.reload.triggered.connect(self.load)
        self.earlier.triggered.connect(lambda: self.change('earlier', self.selected(), None))
        self.later.triggered.connect(lambda: self.change('later', self.selected(), None))
        self.controls()

    def selected(self):
        item = self.list.currentItem()
        return self.rows.get(item.data(Qt.UserRole)) if item else None

    def controls(self):
        row = self.selected()
        writable = bool(self.stamp) and not self.locked and not self.busy
        editable = writable and bool(row and row['rule'] and not row['locked'])
        self.add.setEnabled(writable)
        self.edit.setEnabled(editable)
        self.remove.setEnabled(editable)
        self.more.setEnabled(not self.busy)
        index = self.list.currentRow()
        for action, other in [(self.earlier, index - 1), (self.later, index + 1)]:
            item = self.list.item(other) if 0 <= other < self.list.count() else None
            neighbor = self.rows.get(item.data(Qt.UserRole)) if item else None
            action.setEnabled(bool(writable and row and neighbor and not row['locked'] and not neighbor['locked']))
        self.reload.setEnabled(not self.busy)
        if row and row['rule']:
            rule = row['rule']
            labels = [tr(dict(modes)[rule[key]]) for key, modes in CHOICES.items() if rule[key] != 'ignore']
            if title := rule.get('title_filter'):
                label = 'Titel enthält „{0}“' if title['mode'] == 'contains' else 'Titel genau „{0}“'
                labels.insert(0, tr(label, title['text']))
            if size := rule.get('dimensions'):
                label = '{0} × {1} px beim Öffnen' if size['mode'] == 'initial' else '{0} × {1} px, manuell gesperrt'
                labels.append(tr(label, size['width'], size['height']))
            self.detail.setText(' · '.join([rule['app'], *labels]))
        elif row:
            self.detail.setText(tr('Diese Regel enthält zusätzliche Bedingungen. Öffne den erweiterten Editor.'))
        elif self.stamp:
            self.detail.setText(tr('Noch keine Fensterregeln. Wähle „Neue Regel“, um das Verhalten einer App festzulegen.'))
        else:
            self.detail.clear()
        if row and row['locked']:
            self.detail.setText(tr('Diese Einstellung wird zentral verwaltet.'))

    def showEvent(self, event):
        super().showEvent(event)
        if not self.busy and self.editor is None:
            self.load()

    def load(self):
        row = self.selected()
        self.busy = True
        self.controls()
        self.worker.run(['--window-rules'], lambda reply: self.received(reply, row and row['id']))

    def received(self, reply, select=None):
        self.busy = False
        if not isinstance(reply.get('rows'), list):
            self.status.setText(tr(ERRORS.get(reply.get('error'), 'Fensterregeln konnten nicht geladen werden.')))
            self.stamp = None
        else:
            self.stamp, self.locked = reply['stamp'], reply['locked']
            self.rows = {row['id']: row for row in reply['rows']}
            self.list.clear()
            for row in reply['rows']:
                name = row['name'] or tr('Fensterregel')
                item = QListWidgetItem(name if row['enabled'] else tr('{0} (inaktiv)', name))
                item.setData(Qt.UserRole, row['id'])
                self.list.addItem(item)
                if row['id'] == select:
                    self.list.setCurrentItem(item)
            if self.list.currentRow() < 0 and self.list.count():
                self.list.setCurrentRow(0)
            self.status.setText(tr('Die Regeldatei ist schreibgeschützt oder benötigt den erweiterten Editor.') if self.locked else '')
        self.controls()

    def open_editor(self, row):
        if self.busy or self.editor or self.locked or (row and not self.edit.isEnabled()):
            return
        editor = RuleEditor(self, row['rule'] if row else None)
        self.editor = editor
        editor.submitted.connect(lambda rule: self.change('update' if row else 'add', row, rule))
        editor.finished.connect(self.editor_closed)
        editor.open()
        editor.app.setFocus()

    def open_placements(self):
        if self.editor or self.placement_dialog:
            return
        from settings_window_placements import WindowPlacementDialog
        row = self.selected()
        rule = row.get('rule') if row else None
        editor = WindowPlacementDialog(self, rule['app'] if rule else '')
        self.placement_dialog = editor
        editor.setAttribute(Qt.WA_DeleteOnClose)
        editor.saved.connect(self.status.setText)
        editor.finished.connect(self.placement_closed)
        editor.open()

    def placement_closed(self):
        self.placement_dialog = None

    def editor_closed(self):
        if self.editor:
            self.editor.deleteLater()
            self.editor = None

    def confirm_remove(self):
        row = self.selected()
        if not row or not self.remove.isEnabled():
            return
        if QMessageBox.question(self, tr('Fensterregel entfernen'), tr('Die Regel „{0}“ entfernen?', row['name']),
                                QMessageBox.Yes | QMessageBox.Cancel, QMessageBox.Cancel) == QMessageBox.Yes:
            self.change('remove', row, None)

    def change(self, op, row, rule):
        if self.busy:
            return
        self.busy = True
        self.controls()
        if self.editor:
            self.editor.writing = True
            self.editor.refresh()
        self.worker.run(['--set-window-rule'], self.saved,
                        payload={'op': op, 'stamp': self.stamp, 'id': row and row['id'], 'rule': rule})

    def saved(self, reply):
        if self.editor:
            self.editor.writing = False
            self.editor.refresh()
        if 'rows' not in reply:
            self.busy = False
            self.controls()
            message = tr(ERRORS.get(reply.get('error'), 'Die Fensterregel konnte nicht gespeichert werden.'))
            (self.editor.status if self.editor else self.status).setText(message)
            return
        if self.editor:
            self.editor.accept()
        self.received(reply, reply.get('id'))
        self.status.setText(tr('Gespeichert. Die Fensterverwaltung lädt die Regeln.') if reply.get('notified') else
                            tr('Gespeichert. Die Änderungen gelten ab der nächsten Anmeldung.'))
