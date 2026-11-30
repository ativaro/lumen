"""Optional placement of newly opened application windows."""
from collections import Counter
from PySide6.QtCore import QEvent, Qt, QTimer, Signal
from PySide6.QtGui import QGuiApplication
from PySide6.QtWidgets import (QComboBox, QDialog, QDialogButtonBox, QFormLayout,
    QHBoxLayout, QLabel, QPushButton, QVBoxLayout)

from lumen_i18n import tr
from settings_process import SettingsProcess


def monitor_label(output):
    device = ' '.join(filter(None, (output['manufacturer'], output['model'])))
    name = output['name'] if output['serial'] else tr('Anschluss {0}', output['name'])
    return f"{device} · {name}" if device else name


def identity(output):
    if not output:
        return None
    if output['serial']:
        return ('device', output['manufacturer'], output['model'], output['serial'])
    return ('connector', output['name'], output['manufacturer'], output['model'])


class WindowPlacementDialog(QDialog):
    saved = Signal(str)

    def __init__(self, parent, initial_app=''):
        super().__init__(parent)
        self.setWindowTitle(tr('Bildschirm pro App'))
        self.setWindowModality(Qt.WindowModal)
        self.worker = SettingsProcess(self, 'lumen-app-style')
        self.picker = SettingsProcess(self, 'lumen-app-style')
        self.targets = {}
        self.outputs = []
        self.stamp = None
        self.initial_focus = True
        self.locked = False
        self.runtime = 'unavailable'
        self.writing = self.picking = False
        layout = QVBoxLayout(self)
        layout.setContentsMargins(24, 24, 24, 24)
        layout.setSpacing(16)
        self.intro = QLabel(tr('Auf welchem Bildschirm sollen neue Fenster der Anwendung öffnen?'),
                            wordWrap=True, textFormat=Qt.PlainText)
        layout.addWidget(self.intro)
        form = QFormLayout()
        form.setRowWrapPolicy(QFormLayout.WrapAllRows)
        form.setFieldGrowthPolicy(QFormLayout.AllNonFixedFieldsGrow)
        self.app = QComboBox()
        self.app.setEditable(True)
        self.app.setInsertPolicy(QComboBox.NoInsert)
        self.app.setSizeAdjustPolicy(QComboBox.AdjustToMinimumContentsLengthWithIcon)
        self.app.setMinimumContentsLength(10)
        self.app.setAccessibleName(tr('Anwendung'))
        self.app.lineEdit().setMaxLength(320)
        self.app.lineEdit().setPlaceholderText(tr('App-Kennung'))
        self.app.setEditText(initial_app)
        self.pick = QPushButton(tr('Fenster auswählen …'))
        self.pick.setAutoDefault(False)
        app_fields = QHBoxLayout()
        app_fields.setSpacing(8)
        app_fields.addWidget(self.app, 1)
        app_fields.addWidget(self.pick)
        form.addRow(tr('Anwendung'), app_fields)
        self.output = QComboBox()
        self.output.setAccessibleName(tr('Bildschirm beim Öffnen'))
        self.output.setSizeAdjustPolicy(QComboBox.AdjustToMinimumContentsLengthWithIcon)
        self.output.setMinimumContentsLength(12)
        form.addRow(tr('Bildschirm beim Öffnen'), self.output)
        layout.addLayout(form)
        self.state = QLabel(wordWrap=True, textFormat=Qt.PlainText)
        self.state.setObjectName('muted')
        layout.addWidget(self.state)
        self.status = QLabel(wordWrap=True, textFormat=Qt.PlainText)
        layout.addWidget(self.status)
        self.buttons = QDialogButtonBox(QDialogButtonBox.Save | QDialogButtonBox.Cancel)
        self.save = self.buttons.button(QDialogButtonBox.Save)
        self.save.setText(tr('Speichern'))
        self.save.setObjectName('primary')
        self.buttons.button(QDialogButtonBox.Cancel).setText(tr('Abbrechen'))
        self.reload = self.buttons.addButton(tr('Neu laden'), QDialogButtonBox.ResetRole)
        self.reload.setAutoDefault(False)
        layout.addWidget(self.buttons)
        self.pick.clicked.connect(self.pick_window)
        self.app.currentTextChanged.connect(self.select_app)
        self.output.currentIndexChanged.connect(self.controls)
        self.buttons.rejected.connect(self.reject)
        self.buttons.accepted.connect(self.apply)
        self.reload.clicked.connect(self.load)
        self.hotplug = QTimer(self, singleShot=True, interval=160)
        self.hotplug.timeout.connect(self.outputs_changed)
        app = QGuiApplication.instance()
        app.screenAdded.connect(self.schedule_refresh)
        app.screenRemoved.connect(self.schedule_refresh)
        self.load()

    def event(self, event):
        handled = super().event(event)
        if event.type() == QEvent.LayoutRequest and self.isVisible():
            needed = self.layout().totalHeightForWidth(self.width())
            if needed > self.height():
                self.resize(self.width(), needed)
        return handled

    def message(self, text):
        self.status.setText(text)
        self.status.setVisible(bool(text))

    def fit_choices(self):
        self.adjustSize()
        line = self.app.lineEdit()
        width = max((line.fontMetrics().horizontalAdvance(s) for s in self.targets), default=0)
        extra = max(0, width + line.fontMetrics().averageCharWidth() * 2 - line.contentsRect().width())
        margins = self.layout().contentsMargins()
        wanted = max(self.width() + extra, self.intro.fontMetrics().horizontalAdvance(self.intro.text())
                     + margins.left() + margins.right())
        available = self.parentWidget().window().width() if self.parentWidget() else self.screen().availableGeometry().width()
        width = max(self.width(), min(wanted, available))
        self.resize(width, self.layout().totalHeightForWidth(width))

    def controls(self):
        ready = self.stamp is not None and not self.writing and not self.picking
        self.app.setEnabled(ready)
        editable = ready and self.runtime == 'ready' and not self.locked
        self.app.lineEdit().setReadOnly(not editable)
        self.pick.setEnabled(editable)
        self.output.setEnabled(editable)
        self.reload.setEnabled(not self.writing and not self.picking)
        self.buttons.button(QDialogButtonBox.Cancel).setEnabled(not self.writing)
        app = self.app.currentText().strip()
        self.app.setToolTip(app)
        value = self.output.currentData()
        self.output.setToolTip(self.output.currentText())
        valid_app = bool(app) and len(app.encode()) <= 320 and app.isprintable()
        unique = value is None or sum(identity(o) == identity(value) for o in self.outputs) == 1
        self.save.setEnabled(editable and valid_app and unique and identity(value) != identity(self.targets.get(app))
                             and (value is None or value in self.outputs))

    def load(self):
        if self.writing or self.picking:
            return
        self.stamp = None
        self.message(tr('Bildschirmzuordnungen werden geladen …'))
        self.controls()
        self.reload.setEnabled(False)
        self.worker.run(['--window-placements'], self.loaded)

    def schedule_refresh(self, _screen):
        if self.isVisible():
            self.hotplug.start()

    def outputs_changed(self):
        if not self.isVisible() or self.writing:
            return
        if self.worker.job or self.picking:
            self.hotplug.start()
            return
        self.worker.run(['--window-placements'], lambda reply: self.loaded(reply, preserve=True))

    def loaded(self, reply, preserve=False):
        if not isinstance(reply.get('rows'), list) or not isinstance(reply.get('stamp'), str) or not isinstance(reply.get('outputs'), list):
            self.stamp = None
            self.state.hide()
            self.message(tr('Bildschirmzuordnungen konnten nicht geladen werden.'))
            self.controls()
            return
        previous = self.app.currentText().strip()
        pending = self.output.currentData()
        dirty = preserve and identity(pending) != identity(self.targets.get(previous))
        targets = {row['app']: row['output'] for row in reply['rows']}
        if dirty and targets.get(previous) != self.targets.get(previous):
            self.stamp = None
            self.controls()
            self.message(tr('Die Bildschirme oder Zuordnungen wurden geändert. Lade die Liste neu.'))
            return
        self.targets = targets
        self.stamp = reply['stamp']
        self.locked = bool(reply.get('locked'))
        self.outputs = reply['outputs']
        self.runtime = reply.get('status', 'unavailable')
        self.app.blockSignals(True)
        self.app.clear()
        self.app.addItems(sorted(self.targets, key=str.casefold))
        index = self.app.findText(previous, Qt.MatchExactly) if previous else -1
        self.app.setCurrentIndex(index)
        if previous and index < 0:
            self.app.setEditText(previous)
        self.app.blockSignals(False)
        self.message('')
        self.runtime_state(reply.get('active'))
        self.select_output(pending if dirty else self.targets.get(self.app.currentText().strip()))
        if self.initial_focus and self.isVisible():
            self.initial_focus = False
            self.fit_choices()
            self.app.setFocus(Qt.OtherFocusReason)

    def runtime_state(self, active):
        messages = {
            'ready': '',
            'disabled': tr('Die Bildschirmplatzierung ist in KWin deaktiviert. Gespeicherte Zuordnungen werden nicht angewendet.'),
            'missing': tr('Die Erweiterung für die Bildschirmplatzierung ist nicht installiert.'),
            'unavailable': tr('Die Fensterverwaltung ist für die Bildschirmplatzierung nicht erreichbar.'),
        }
        note = messages.get(self.runtime, messages['unavailable'])
        if self.runtime == 'ready':
            if self.targets and active is False:
                note = tr('Die Zuordnungen sind in dieser Sitzung noch nicht aktiv. Beim nächsten Speichern oder Anmelden wird die Erweiterung geladen.')
            if not self.outputs:
                note = ' '.join(filter(None, (note, tr('Keine aktiven Bildschirme gemeldet.'))))
        if self.locked:
            note = ' '.join(filter(None, (note, tr('Die Bildschirmzuordnungen sind schreibgeschützt.'))))
        self.state.setText(note)
        self.state.setVisible(bool(note))

    def select_app(self):
        self.select_output(self.targets.get(self.app.currentText().strip()))

    def select_output(self, current):
        self.output.blockSignals(True)
        self.output.clear()
        self.output.addItem(tr('Normal platzieren'), None)
        counts = Counter(identity(candidate) for candidate in self.outputs)
        index = 0
        for candidate in self.outputs:
            name = monitor_label(candidate)
            ambiguous = counts[identity(candidate)] > 1
            if ambiguous:
                name = tr('{0} (nicht eindeutig)', name)
            self.output.addItem(name, candidate)
            i = self.output.count() - 1
            self.output.setItemData(i, name, Qt.ToolTipRole)
            self.output.model().item(i).setEnabled(not ambiguous)
            if identity(current) == identity(candidate) and (not ambiguous or candidate == current):
                index = i
        if current and not index:
            name = tr('{0} (nicht eindeutig)' if counts[identity(current)] else '{0} (nicht verbunden)', monitor_label(current))
            self.output.addItem(name, current)
            index = self.output.count() - 1
            self.output.setItemData(index, name, Qt.ToolTipRole)
            self.output.model().item(index).setEnabled(False)
        self.output.setCurrentIndex(index)
        self.output.blockSignals(False)
        self.controls()

    def pick_window(self):
        if not self.pick.isEnabled():
            return
        self.picking = True
        self.controls()
        self.message(tr('Klicke auf ein Anwendungsfenster. Escape bricht die Auswahl ab.'))
        self.picker.run(['--pick-window-class'], self.picked, timeout_ms=95000)

    def picked(self, reply):
        self.picking = False
        if reply.get('app'):
            self.app.setEditText(reply['app'])
            self.message('')
        elif reply.get('error') == 'cancelled':
            self.message('')
        else:
            self.message(tr('In einem anderen Fenster läuft bereits eine Fensterauswahl.') if reply.get('error') == 'busy' else
                         tr('Keine App-Kennung erkannt. Wähle ein normales Fenster oder gib die Kennung ein.'))
        self.controls()
        (self.output if reply.get('app') else self.pick).setFocus(Qt.OtherFocusReason)

    def apply(self):
        if not self.save.isEnabled():
            return
        request = dict(stamp=self.stamp, app=self.app.currentText().strip(), output=self.output.currentData())
        self.writing = True
        self.message(tr('Bildschirmzuordnung wird gespeichert …'))
        self.controls()
        self.worker.run(['--set-window-placement'], lambda reply: self.applied(reply, request), payload=request)

    def applied(self, reply, request):
        self.writing = False
        rows = reply.get('rows')
        if isinstance(rows, list) and next((r['output'] for r in rows if r['app'] == request['app']), None) == request['output']:
            if request['output'] is None:
                note = tr('Bildschirmzuordnung entfernt.')
            elif reply.get('status') == 'disabled':
                note = tr('Zuordnung gespeichert. Die Bildschirmplatzierung ist in KWin deaktiviert.')
            elif reply.get('status') != 'ready' or not reply.get('notified'):
                note = tr('Zuordnung gespeichert. Die Fensterverwaltung hat die Aktivierung nicht bestätigt.')
            else:
                note = tr('Bildschirmzuordnung gespeichert.')
            self.saved.emit(note)
            self.accept()
            return
        self.stamp = None
        self.controls()
        messages = {'changed': tr('Die Bildschirme oder Zuordnungen wurden geändert. Lade die Liste neu.'),
                    'locked': tr('Die Bildschirmzuordnungen sind schreibgeschützt.'),
                    'busy': tr('Ein anderes Fenster speichert gerade. Versuche es gleich erneut.')}
        self.message(messages.get(reply.get('error'), tr('Bildschirmzuordnung konnte nicht gespeichert werden.')))
        self.reload.setFocus(Qt.OtherFocusReason)

    def reject(self):
        if not self.writing:
            self.picker.cancel()
            super().reject()
